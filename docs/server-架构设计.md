# Server 架构设计

> 2026-11-19。进程模型、调度器、长轮询、启动关闭、配置、测试策略。
>
> **模块划分和依赖方向不在本文**——它们在 `docs/server-模块划分.md`。
> 两者曾经写在一起，导致同一件事有两份说法；现在只有一份。
>
> 其余文档：数据形状 `server-数据模型.md`、接口 `api.md`。

---

## 一、一句话

**单进程、单事件循环、状态全在数据库、一个协程推进时间。**

四个决定，其余全部从这里推出来。

| # | 决定 | 为什么 |
|---|---|---|
| 1 | 单进程单 worker | 调度器在多个进程里会重复执行「开下一局」和「冻结快照」 |
| 2 | **一条连接、一个专用线程跑 SQLite**（L66） | 同步调用不能跑在事件循环上——见 §2.2 的实测 |
| 3 | 状态的唯一真相在数据库 | 重启能续跑；判题机并发 claim 安全 |
| 4 | 一个调度协程 | 状态只有一个写者，不加锁 |

---

## 二、进程模型

```
┌────────────────────── uvicorn（1 个进程，1 个事件循环）──────────────────────┐
│                                                                             │
│   HTTP 路由（组装见 api/app.py）                                              │
│   ├── /api/auth/*        用户认证                                             │
│   ├── /api/problem*     题目、提交、匹配、榜单                                │
│   ├── /api/sandbox/*     判题机（长轮询 + 交结果）                             │
│   └── /*                 前端静态文件 + SPA 兜底                               │
│                                                                             │
│   长轮询协程 × N         每个挂着的判题机一个（await sleep 1 秒，循环）          │
│   调度协程 × 1           while True: tick(); await sleep(1)                    │
│                                                                             │
│        ↓ await database.run(work)  ← 唯一入口，见 core/database.py            │
│                                                                             │
│   ┌──────────── heurena-db 线程（唯一）────────────┐                          │
│   │  SQLite（WAL，单连接，check_same_thread=True）  │                          │
│   └────────────────────────────────────────────────┘                          │
└─────────────────────────────────────────────────────────────────────────────┘
```

### 2.1 为什么不用多进程

`uvicorn --workers N` 会起 N 个独立进程，每个都有自己的调度协程。两个调度器会：

- 各自给同一个 match 开下一局 → 重复开局
- 各自生成一份结束快照 → `INSERT` 撞主键或者插进两份

派发和结果处理是安全的（带条件的 `UPDATE`，只有一个能改到那行）。但上面两个不是。

**部署约束：不能用 `--workers`。**

要真正支持多进程，得给调度器加一个「谁是调度器」的选举，那就是引入了分布式锁。20 个用户不需要。

### 2.2 SQLite 跑在专用线程上（L66）

FastAPI 是异步的，`sqlite3` 是同步的。这里曾经选了「直接在事件循环里调」，
理由是「一个走索引的单行查询是微秒级，人感觉不到」。**2026-11-24 的实测
证明这个前提不成立。**

生产库上（8 个玩家、2671 局）：

| 现象 | 实测 |
|---|---|
| 1 个 `/ladder` | 0.14 s |
| 3 个并发 `/ladder` | **每个 1.31 s** |
| `/ladder` 跑着时，一个 2 ms 的端点 | **270 ms** |

三条 0.14 s 的查询排队就是 0.42 s，但每个请求都等了 1.31 s——因为它们
**串行地占着事件循环**，连接受理、静态文件、调度器都被一起停住。
「微秒级」对单行查询成立，对榜单那种每行几个相关子查询的语句不成立。

现在：`core.database.Database` 独占一条连接和一个 worker 线程，路由写
`await query(request, work)`。三种做法里选的是「丢到线程池」的一个变体：

| 做法 | 结论 |
|---|---|
| 直接在事件循环里调 | **放弃**。慢查询停掉整个服务器 |
| 线程池（每条线程一个连接） | **放弃**。`db.transaction` 用 `BEGIN IMMEDIATE`，多个流程在一个事务里先读后写；第二个写者会和自己在 WAL 下死锁 |
| `aiosqlite` | 内部也是线程池，同样多连接；且要重写全部调用点 |
| **一条连接 + 一个专用线程** | **选这个**。保持单写者语义，等待离开事件循环 |

实测：

| 场景 | 改前 | 改后 |
|---|---|---|
| 3 个并发 `/ladder` | 每个 1.31 s | 0.16 / 0.29 / 0.42 s |
| 2 秒重查询期间的**不碰库**请求 | 2 s | **1.6 ms** |
| 2 秒重查询期间的**要读库**请求 | 2 s | 2.05 s |

**代价明说**：数据库工作仍然串行。两个都要读库的请求会排队，第二个等
第一个的查询时间。这不是回退——改前它们也是串行的，只是排队发生在事件
循环里，把不碰库的请求一起拖住了。单连接换来的东西是：事务语义、单写者、
`check_same_thread` 守卫都没变。

### 2.2.1 榜单为什么是一次聚合（L68）

`live_ladder` 原来对每个玩家、每列各跑一个相关子查询，7 个：

```sql
SELECT u.username, r.value,
       (SELECT COUNT(*) FROM versus_records JOIN records JOIN matches WHERE ...),  -- wins
       (SELECT COUNT(*) ... 同样的三表 join ...),                                  -- losses
       ...                                                                         -- × 7
  FROM ratings r
```

12 个玩家就是 84 遍同样的三表扫描。改成扫一遍、按玩家分组
（`membership.record_totals_sql()`），`live_ladder` 和冻结快照都
`LEFT JOIN` 那个子查询：

| | 每列一个子查询 | 一次聚合 |
|---|---|---|
| ladder（生产库，12 人 2740 局） | 145 ms | **51 ms** |
| 冻结（11 行快照） | — | 58 ms |

**为什么不做增量计数。** 曾经认真考虑过把 wins/losses/... 落成 `ratings`
上的列、在结算时累加（那样是 ~0.1 ms，与数据量无关）。否决的理由是它换来的是
「现在付复杂度，换一个很久以后才可能需要的收益」：

- 现算永远和数据一致，不需要校验工具来证明它还对；
- 新玩家、新赛道自动正确，不用找全所有初始化路径；
- 迁移、回填、`settle` 的改动面都省了。

线性增长的成本是可测的：约 1.7 ms / 100 局。什么时候重新考虑？**当 ladder
成为最慢的接口且超过约 300 ms**，也就是约 1.5 万局之后。那时再做增量计数，
并带着一个「重算一遍和落库值比对」的工具一起做。

**什么时候该重新考虑**：如果哪天「两个读库请求排队」本身成了瓶颈（而不是
某一条查询慢），那才需要连接池——那时要先解决 `BEGIN IMMEDIATE` 的嵌套
事务问题，不是换个连接就行。

### 2.3 一个连接

整个进程一个 SQLite 连接，`check_same_thread=True`——而且真的只有一个线程用它。

**连接在 `heurena-db` 线程上创建**（L66）。`db.connect` 的
`check_same_thread=True` 不再是「反正只有一个线程」的顺手默认值，而是
守卫：任何试图从事件循环线程直接用它的人会立刻拿到
`ProgrammingError`，而不是偶发的数据竞争。`core/database.Database`
懒创建它，且只在那个线程里创建。

启动时：

```python
conn = sqlite3.connect(db_path, isolation_level=None)  # 手动控制事务
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("PRAGMA foreign_keys=ON")
conn.execute("PRAGMA busy_timeout=5000")
```

`isolation_level=None` 意味着**自动提交模式**——每条语句自己是一个事务，除非你显式 `BEGIN`。这正好对应数据模型里「单语句天然原子」的说法。

**建表顺序**（三个 schema 文件有外键依赖）：

```
1. core/schema.sql       users, invites, sessions, problems, sandboxes, refusals
2. dispatch/schema.sql   records  ──► references problems
3. versus/schema.sql     submissions, matches, versus_records, ratings, rating_snapshots
                         其中 versus_records ──► references records, matches
```

**跨包的 `REFERENCES` 是允许的**：同一个 SQLite 文件，`foreign_keys=ON` 只要求被引用的表已经存在。所以顺序错了会在建表时直接报错，不会静默。

---

## 三、调度器

### 3.1 形状

```python
async def run_forever(database, config):
    while True:
        try:
            moment = clock.now()
            await _step_async(database, "reclaim", ...)     # 各自一个事务
            await _fire_events_async(database, moment)      # 每个事件一个事务
            await _step_async(database, "advance", ...)
            await _step_async(database, "sessions", ...)
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(config.TICK_SECONDS)
```

**除了事件那一批，每个 step 是数据库线程上的一次独立事务。** 分开 `await`
而不是合成一次调用，是因为它们的失败要互相隔离——`_rating` 在缺行时会抛
`KeyError`，而组织者直接改库是允许的操作（L12/L31），一个步骤的异常不能
回滚另一个步骤的恢复工作。

**事件那一批，每个事件也各自一个事务**（`core/events.py`）。工程题在
`endsAt` 开始系统测试、对战题在 `endsAt` 冻结榜单，都是「到点触发」的事件；
一个事件抛异常，不能回滚另一个已经提交的事件，也不能让下一 tick 停止重试。
详见 `server-模块划分.md` §3.4。

**`tick()` 抛异常不退出循环。** 一次失败不该让调度器死掉；下一轮会重试。异常记日志。

### 3.2 时钟不是主路径

**推进由事件驱动，tick 只是兜底。**

改动前 tick 是唯一的推进入口，所以每一件事都要等最多 1 秒：

| 事件 | 现在谁推 |
|---|---|
| 一局结果到达 | `dispatch.api.result` → 该题型的 `advance.on_result`（同一事务） |
| 提交代码 / 请求匹配 / 取消匹配 | 对应的端点 → `advance.push_queue`（同一事务） |
| 到点触发的事（`endsAt`：冻结榜 / 系统测试） | tick 的 `_fire_events`，每个事件各自一个事务 |
| 其它时间造成的状态变化（超时、到期、失效） | tick |

实际差别很大：真 sandbox 跑一局五子棋在同一秒内就结束了，等 tick 意味着一半时间是空等。探针 E 的十局耗时从 13.4 秒降到 2.1 秒。

事件路径的每一步都是**幂等的、从数据库状态推出来的**，所以 tick 再跑一遍不会改变任何东西。tick 存在的理由是覆盖事件路径覆盖不到的情况：

- 管理员直接改数据库（L12/L31 允许）
- 进程在两条语句之间崩溃
- 有人写了新题型但忘了注册推进器

`versus/advance.py` 里的 `_finish_completed_matches` 就是因为这个理由保留在 tick 里：它不是主路径，是一致性检查。代价是每秒一次索引扫描（微秒级）。

### 3.3 每步一个事务，不是一个

```python
# scheduler.py —— 组装点，同时 import dispatch / versus / engineering / core
reclaimed = _step("reclaim", records.reclaim_expired)   # 事务 1
           _fire_events(moment)                          # 每个事件一个事务
           _step("advance", versus.advance)             # 事务 2
           _step("sessions", accounts.cleanup_sessions) # 事务 3
```

**三步以前共用一个事务，那是个真 bug。** `advance` 抛异常会连带回滚 `reclaim_expired`——超时的评测收不回来，而且下一轮还会再回滚一次。`_rating()` 在 ratings 行缺失时抛 `KeyError`，而管理员删一行就是这种情形，所以这个失败不需要任何代码 bug 就能触发。

一个组件的问题不能让另一个组件的恢复机制失效。`_step` 捕获异常并记日志，下一步照常执行。

**第 1 步必须在第 2 步之前。** 不先回收超时的话，第 2 步会以为「这个 match 有在途的局」而不开下一局——但那一局其实已经死了。

**第 3 步和顺序无关**，放在最后只是习惯。

### 3.4 `versus.advance` 做什么

三个入口，都调用下面这组函数：

```python
run(cur, now, gate)                # tick：全部四个
on_result(cur, record_id, now, gate)   # 结果到达：2a 结束判定 + 2b 开下一局
push_queue(cur, now, gate)             # 池子变大了：升格 + 开第一局
```

```
2a. running 但没有在途 record 的 match
    → 数有效局；满 games_target 就标 finished，否则开下一局
    → 抽不到对手：什么都不做，match 保持 running（阻塞在评测中，L20 手动处理）

2b. 闸门：每个 (题, 赛道) 最多 MAX_RUNNING_PER_PROBLEM 个 running（默认 1，L48）
    → 按 queued_at, id 扫整条队列
    → 这个题的这个赛道还有空位、且能从同赛道的池子里抽到对手 → 升格为 running
    → 否则跳过，继续看下一行
    → 不同题、同一题的不同赛道各占各的位，所以可以同时跑

3.  到 ends_at 且这条赛道还没有快照的 (题, 赛道)
    → INSERT rating_snapshots（只含在这条赛道上打过有效局、且未被冻结的人）
```

**闸门是按「题 + 赛道」的，不是全局的。** 两道题、或同一道题的两条赛道同时跑没有 Elo 问题——它们不共享池子，也不共享 rating。但**同一个赛道上**两个 match 同时跑会有问题：两边都按各自结果写入时的 rating 快照算分，其中一笔的期望值是用另一笔之前的分数算的，玩家看到的分数变化两笔加起来对不上。

所以 `MAX_RUNNING_PER_PROBLEM = 1` 是默认值，也是设计意图。机制支持改成更大的数，但那个选择会把上面这个问题带回来。

**扫描不取队头。** 以前是「取全局队头，不行就停」——闸门按题之后那就不成立了：队头所属的题满了或者没人，不代表它后面那道题不能跑。所以 `_promote` 走完整条队列，能起的都起。队列顺序仍是 `queued_at, id`，所以在**能起的那些**里，最早的先起。

**`on_result` 的顺序不能反**：先判结束，再开下一局。反了的话第十局之后会多开一局。

细节见数据模型 §4 和 `server-模块划分.md`。

---

## 四、长轮询

### 4.1 形状

```python
async def handle_work(request, token):
    # 1. S37 拒旧迎新：这个 token 已经挂着一条？旧的立刻回 204
    old = waiting.pop(token, None)
    if old:
        old.release(204)

    # 2. 挂住 30 秒
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with db.transaction() as cur:
            record = dispatch.record.claim(cur, token)   # 同步，微秒级
        if record:
            return respond(200, build_pack(record), date=record.dispatched_at)
        await asyncio.sleep(1)

    return respond(204, None)
```

### 4.2 为什么是「每秒重试」而不是「被唤醒」

被唤醒需要维护「开了新局之后要叫醒哪台判题机」的关系。那是一个容易写错的东西：忘了通知不会报错，只是变慢。

重试只依赖数据库。versus 开了局，判题机的循环下一秒自己看到。

**代价**：最坏 2 秒延迟（调度器 1 秒 + 长轮询 1 秒）。对 30 秒量级的评测不重要。

### 4.3 派发是「抢」，不是「推」

```sql
UPDATE records
   SET state='dispatched', key=?, dispatched_at=?, deadline_at=?,
       sandbox_token_hash=?, dispatches=dispatches+1
 WHERE id = (
   SELECT r.id FROM records r
    WHERE r.state='created'
      AND NOT EXISTS (SELECT 1 FROM refusals f
                       WHERE f.record_id=r.id AND f.sandbox_token_hash=?
                         AND f.refused_at > ?)
    ORDER BY r.created_at, r.id LIMIT 1)
RETURNING *;
```

两台判题机同时来要，数据库保证只有一个能改到那行。另一个改到 0 行，继续等。

**Server 不需要知道有几台判题机。** 加一台 = 往 `sandboxes` 表插一行。代码不改。

### 4.4 派发包怎么组装

```python
players = resolve_files(cur, record.files)     # 题型注入的解析器（或字面量）
evaluation_ms = packs.evaluation_wall_ms(pack)         # 题包 limits.evaluationMs
judge_wall_ms = evaluation_ms                         # judge 拿声明值原值
evaluation_wall_ms = hard_wall_ms(evaluation_ms)      # 沙箱硬钟 = 声明值 + 外加余量

pack = {
    "evaluationId": str(record.id),
    "key": record.key,
    "judge": {
        "entry": pack.judge_path,
        "files": {**pack.judge_files(),
                  "heurena.json": json.dumps({
                      "seed": record.seed,
                      "budget": {"judgeWallMs": judge_wall_ms}})},
    },
    "players": players,                 # 由解析器从 record.files 得到
    "models": models,                   # 模型清单 [{hash, bytes}]
    "limits": {name: pack.limits[name] for name in packs.LIMIT_NAMES},
    "judgeMemMb": pack.judge_mem_mb,
    "evaluationWallMs": evaluation_wall_ms,
    "judgeWallMs": judge_wall_ms,
    "maxPlayers": record.players,
}
```

**`/work` 不读 `submissions` 表**——选手代码的引用在 `record.files` 里，解析器按题型把它变成 `players`。`judge.files` 只含题包入口、`resources` 和 `heurena.json`，`judgeWallMs` 也写进 `heurena.json` 供 judge 自设 deadline（时限契约见 `api.md` §9 与 `server-数据模型.md` §4.8）。

**`maxPlayers` 也从 `records` 读**，不从题型取。建 record 时由题型填（`versus` 填 2），之后 dispatch 只存和读。

这和 `players` 是同一个模式：**建局那一刻题型决定的东西，写进 record；派发时 dispatch 只读自己的表。** 所以 `dispatch/` 对 `versus/` 零依赖，连一行 import 都不需要。

### 4.5 `Date` 头

派发响应的 `Date` 必须是 `record.dispatched_at` 的值，不是「现在」。

Sandbox 用它校准评测墙钟的起点（S80）。差了这几十微秒，最坏后果是每次 `wall_killed` 都晚到一点，然后被自己的 409 丢掉。

**FastAPI 会自动给响应加 `Date` 头。** 要确认它用的是我们给的值，或者覆盖掉它。这条要在实现时实测——`对接报告` §7.4 在 `http.server` 上踩过一次。

---

## 五、启动与关闭

### 5.1 启动顺序

```
1. 解析参数（--db、--problems-dir、--port、--secure-cookies）
2. 连数据库，PRAGMA，检查 user_version
   - 0 → 按顺序执行三个 schema.sql，设 user_version=<最新迁移版本>
   - N>0 → 依次执行 `src/heurena_server/migrations/` 里版本大于 N 的脚本，每步连同版本号一个事务
   - 迁移期间关外键，跑完 `PRAGMA foreign_key_check`，有悬空引用就报错不启动
3. 作废所有在途的评测（Q1 已定）
   UPDATE records SET state='created', key=NULL WHERE state='dispatched'
4. 加载题包（core.packs）
   - 每个题：校验 → 算指纹 → 写库
   - endsAt 变了 → 拒绝这个题
   - 指纹变了 → 允许，记警告
   - 加载失败的题 → 跳过，记错误
5. 起调度协程
6. 起 uvicorn（单 worker）
```

**第 3 步为什么不能省。** 重启意味着「我不知道这些局现在什么状态了」。判题机可能还在跑，也可能早就死了；结果可能还在路上。不主动作废的话：

- 旧结果回来会被当成有效结果（key 还对得上），正常结算
- 而调度器又会重派这一局（`deadline_at` 过期后），可能被另一台机器跑第二遍
- 两份结果都会到达——第一份结算，第二份因 key 已换回 409

结果是「可能算了一局旧代码的结果」。作废掉 key 之后，旧结果回来一律 409，新派发的结果才被接受。

代价是重启时那一局白跑（S40 已接受）。

**加载题包在第 4 步。** 加载失败的题不该出现在接口里。

### 5.2 关闭

收到 SIGTERM / SIGINT：

```
1. 停调度协程
2. 等在途的 HTTP 请求结束（uvicorn 的默认行为）
3. 关数据库连接
```

**关闭时不需要清理在途的评测。** 它们会在**下一次启动的第 3 步**被作废。

判题机那边呢？它的长轮询会断，然后按协议退避重连（1/2/4/8/16 秒，5 次后转 30 秒慢重试，永不退出——S68）。所以 Server 重启不会弄死判题机。**它可能还在跑重启前那一局**——那一局的结果回来时会因为 key 已作废而得到 409，Sandbox 记日志后丢弃（S39）。

---

## 六、配置常量

全部在 `config.py`，一处改全处生效：

| 常量 | 默认 | 出处 |
|---|---|---|
| `MAX_RUNNING_PER_PROBLEM` | 1 | 已定：可配。按题，不是全局 |
| `DELIVERY_WALL_MS` / `UPLOAD_WALL_MS` / `TAIL_RATIO` / `TAIL_MIN_MS` | 120000 / 60000 / 0.05 / 2000 | `dispatch/api.py`：key 期限与外加的 judge 收尾余量（`hard_wall_ms`） |
| `REFUSAL_COOLDOWN_SECONDS` | 5 | 对接报告 §2.6 |
| `TICK_SECONDS` | 1 | 本文 |
| `LONG_POLL_HOLD_SECONDS` | 30 | 协议 §3.1 |
| `SESSION_TTL_DAYS` | 30 | 接口契约 |
| `CODE_MAX_BYTES` | 262144 | 接口契约 |
| `PASSWORD_MIN_LENGTH` | 8 | 已定 |
| `OUTCOME_MAX_BYTES` | 1048576 | S51 |

**题型自己的常量在题型里**，不在这个表：

| 常量 | 值 | 位置 | 出处 |
|---|---|---|---|
| `PLAYERS` | 2 | `versus/rules/__init__.py` | S58 |
| `GAMES_PER_MATCH` | 10 | `versus/rules/__init__.py` | L5 |
| `ELO_INITIAL` | 1500 | `versus/rules/elo.py` | L6 |
| `ELO_K` | 32 | `versus/rules/elo.py` | L6 |
| `MATCHMAKING_SIGMA` | 200 | `versus/rules/matchmaking.py` | L9 |

**评测总期限由题包声明**：`limits.evaluationMs` 必填、无默认值，两题型共用；`judgeWallMs` 即该声明值，沙箱硬钟 `evaluationWallMs = evaluationMs + max(TAIL_MIN_MS, ceil(evaluationMs × TAIL_RATIO))`。字段定义与常量见 `api.md` §9。

---

## 七、测试策略

三层，从便宜到贵。

| 层 | 测什么 | 要数据库吗 | 要 HTTP 吗 |
|---|---|---|---|
| 纯函数 | `versus/rules/` 里的全部 | 不要 | 不要 |
| 数据层 | 每条 SQL、并发 claim、幂等、超时回收 | 内存 SQLite | 不要 |
| 端到端 | 全部端点 + 假判题机 | 真文件 SQLite | 要 |

**标准照抄执行层**：能真跑就真跑，不 mock 数据库。`sqlite3.connect(":memory:")` 是真实的 SQLite，不是 mock。

调度器的 `tick()` 可以脱离时间测：传一个假的 `now` 进去，构造「有超时的局」「有该开局的 match」等状态，调用 `tick`，断言数据库状态。

**不 mock 的东西**：SQLite、FastAPI 的 TestClient（它跑真的 ASGI 应用）。

**要 mock 的**：判题机（用一个假的长轮询客户端）。

---

## 八、已知边界

这些是**接受的代价**，不是待办。

| 边界 | 后果 |
|---|---|
| 单进程 | 不能 `--workers N`；一个进程挂了全站停 |
| 同步 SQLite | 一条慢查询会卡住整个服务器 |
| 每秒轮询 | 状态变化最坏延迟 2 秒（调度 1 秒 + 长轮询 1 秒） |
| 无限重派 | 一个坏题包会一直卡住队列，直到人工处理（L20） |
| `records.files` 存代码内容 | 每局多存约 8 KB（两份代码）；1000 局约 8 MB/年 |
| 没有强制下线 | cookie 泄漏只能等 30 天或手动删库 |
| 没有登录限流 | 知道用户名就能无限试密码 |
| 没有管理员接口 | 看数据靠 `sqlite3` 命令行 |
| 题面和榜单公开 | 未登录能看到参与者的用户名和分数 |

---

## 九、还没定的

| # | 问题 | 什么时候需要 |
|---|---|---|
| 1 | 日志格式（JSON 还是文本） | 写第一行代码时 |
| 2 | 数据库备份方式 | 上线前 |
| 3 | 部署形态：Server 跑在哪、判题机在哪 | 上线前 |
| 4 | ~~是否需要 `/healthz`~~ → **已有** `GET /api/sandbox/status`（见 `api.md` §6）；服务器自身的存活由进程管理看 | 已解决 |
| 5 | 是否要做多进程（需要调度器选举） | 单进程撑不住时（16 核机器上不可能） |
| 6 | `records.files` 的代码内容上限 | 实现时（目前只受题目提交上限 256 KB 间接约束） |
