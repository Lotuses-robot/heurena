# Server 模块划分

> 2026-11-19。三个包、它们各自的表、唯一的接口和仅有的接缝。
>
> **本文取代 `server-架构设计.md` §五（模块划分）与 §六（请求路径）。**
> 其余章节仍然有效。数据表形状见 `server-数据模型.md`（待按本文修订）。

---

## 零、为什么是三个包

平台做一件原子的事：

> 把代码交给题包 → 派发给判题机 → 拿回结果 → 记下来。

这句子里的每一段都只依赖「评测」这个原语，**不依赖题目类型**。而对战题需要的东西
（对手、天梯、rating、10 局一次）全部在这句原子操作**之外**。

所以：

| 包 | 管什么 | 认不认识对战 |
|---|---|---|
| `core/` | 账号、题目、题包文件、判题机身份 | 不认识 |
| `dispatch/` | `records` 与派发状态机、两个判题机端点 | 不认识 |
| `versus/` | 对战题的全部：规则、表、推进、结算、用户端点 | 就是它 |

---

## 一、目录

```
src/heurena_server/
├── migrations/
│   ├── __init__.py       按 user_version 依次应用升级脚本（见 §5.1）
│   ├── v1.sql            v1 结构的冻结副本，只给升级测试用
│   └── 002_tracks.sql    v1 → v2：每题的键加上赛道
│
├── core/
│   ├── db.py             连接、PRAGMA、transaction()、create_schema()
│   ├── database.py       一条连接 + 一个专用线程，`await database.run(work)`（L66）
│   ├── schema.sql        users / invites / sessions / problems / sandboxes
│   ├── accounts.py       邀请码、scrypt、cookie
│   ├── packs.py          扫目录、校验 meta.json、算指纹、读题目文件
│   └── api.py            /api/auth/*、/api/problem*、/resources
│
├── dispatch/
│   ├── schema.sql        records / refusals
│   ├── record.py         五个原语
│   └── api.py            /api/sandbox/work、/api/sandbox/result
│
├── versus/
│   ├── schema.sql        submissions / models / matches / versus_records / ratings / rating_snapshots
│   ├── rules/            elo / matchmaking / outcomes / membership（纯函数与 SQL 片段）
│   ├── advance.py        排队、抽对手、建 record、冻结快照
│   ├── settle.py         一个有效结果 → 评分、违规、冻结、推进 match（都按赛道）
│   └── api.py            tracks / submission / match / ladder / games
│
├── scheduler.py          每秒推进（组装点）
└── api/app.py            组装端点（组装点）
```

---

## 二、接口

### `dispatch.record` —— 五个原语，全部收 `cursor`

```python
create(cur, problem_id: str, seed: str, files: dict[str, str],
       players: int) -> int
    """建一条 state='created' 的 record。
    files 和 players 原样存进 records，dispatch 之后只读不解释。"""

claim(cur, sandbox_token: str) -> Record | None
    """挑一条可派的、这台机器没拒过的，改成 dispatched。一条 UPDATE 完成。"""

finish(cur, key: str, payload: dict) -> FinishResult
    """按 key + state 原子地判定这次结果有效与否。
    返回 ok / duplicate / expired，以及 record。不解析 payload 的语义。"""

reclaim_expired(cur, now: str) -> int
    """deadline_at 过了还在 dispatched 的，改回 created、清 key。"""

invalidate_all_on_restart(cur) -> int
    """启动时把全部 dispatched 改回 created、清 key。"""
```

**参数只有通用类型**：字符串、dict、整型。没有一个对战概念。

`finish` 的三种结果对应协议：

| 结果 | 含义 | HTTP |
|---|---|---|
| `ok` | 当前这次派发的结果 | 200（继续交给 handler） |
| `duplicate` | 已经处理过的 key | 200，什么都不做 |
| `expired` | 已被回收/重派，或不认识的 key | 409 |

### `versus.settle.apply` —— 结果语义

```python
apply(cur, record: Record, payload: dict) -> None
    """在 dispatch 的事务里调用。
    record.state 已经是 finished，payload 已验过是 JSON 对象且 ≤ 1 MB。
    抛异常 → 整个事务回滚 → /result 回 500。"""
```

**不碰 HTTP、不返回状态码。**

### `core.packs` —— 题包

```python
read_problem_files(problem) -> dict[str, str]
    """题目目录里的全部文件（除 meta.json）。磁盘每次重读，不缓存。"""
```

---

## 三、两处接缝，都在组装点

### 3.1 `/api/sandbox/result` —— 收束在 dispatch

```
POST /api/sandbox/result                        dispatch/api.py
  ├── Bearer 认证（core.sandboxes）
  ├── 验 payload：JSON 对象、≤ 1 MB
  │
  ▼ BEGIN IMMEDIATE
  ├── r = records.finish(cur, key, payload)
  ├── duplicate → COMMIT, 200
  ├── expired   → ROLLBACK, 409
  └── ok        → kind = problems.kind WHERE id = record.problem_id
                  handlers[kind](cur, r.record, payload)
                  COMMIT, 200
```

**`/result` 只有一个实现。** 加题型时这段代码不改。

注册表只有一条映射，在 `api/app.py`：

```python
HANDLERS = {"versus": versus.settle.apply}
dispatch.api.configure(HANDLERS)
```

未知 kind → 回 500 `internal_error`，日志写清 kind。那是 app.py 漏注册，属于配置错误。

### 3.2 `/api/sandbox/work` —— 不经过 versus

```
GET /api/sandbox/work                          dispatch/api.py
  ├── Bearer 认证
  ├── r = records.claim(cur, token)
  ├── 没抢到 → 204（挂满 30 秒）
  └── 抢到   → files = {**packs.read_problem_files(problem), **record.files}
               payload 里的 killLimits 由 problems 的两个预算字段算出：
                 wallMs = 2 × estimated_duration_ms
                 memMb  = total_memory_mb
               maxPlayers = record.players
               Date 头 = record.dispatched_at
```

**`/work` 不需要 versus。** `record.files` 里已经是选手代码内容，`record.players` 里已经是玩家数。

**`players` 和 `files` 是同一个模式**：建局那一刻题型决定的东西，写进 record；派发时 dispatch 只读自己的表。所以 `dispatch/` 对 `versus/` 零依赖——连一行 import 都不需要。

### 3.3 `scheduler.py` —— 每秒，但不是主路径

推进发生在**事件里**，不是每秒：

```python
# 结果到达 —— dispatch/api.py，和结算同一个事务
handlers[kind](cur, record_id=..., outcome=..., now=...)
advancers[kind](cur, record_id=..., now=..., gate=...)

# 用户操作 —— api/app.py，和写入同一个事务
POST/PUT/DELETE match 或 submission  →  versus.advance.push_queue(cur, now, gate)
```

tick 只处理**时间造成的**状态变化，而且**每步一个事务**：

```python
_step("reclaim",  records.reclaim_expired)     # 超时的评测回池子
_step("advance",  versus.advance)              # 兜底：补上事件路径漏掉的
_step("sessions", accounts.cleanup_sessions)
```

分开的理由：以前三步共用一个事务，vs. 抛异常会连带回滚 `reclaim_expired`。详见 `server-架构设计.md` §3.2–3.3。

启动时额外一次：

```python
dispatch.record.invalidate_all_on_restart(cur)     # 见数据模型 §4.5
```

---

## 四、建 record 时传内容，不传 id

```python
# versus/advance.py
records.create(
    cur,
    problem_id=problem.id,
    seed=secrets.token_hex(16),
    files={
        "player_a.py": roster_code(player_a),
        "player_b.py": roster_code(player_b),
    },
)
```

**为什么传内容**（而不是 `{"player_a.py": 42}` 这样的 id）：

| | 传 id | **传内容** |
|---|---|---|
| `/work` 需要 versus 吗 | 需要（读 submissions） | **不需要** |
| 回调 / resolver | 要 | **不要** |
| record 自包含吗 | 否 | **是** |
| 存储 | 几十字节 | 约 8 KB |

**代价**：同一段代码在 `submissions` 和 `records` 各存一份。1000 局约 8 MB/年。

**换来**：派发路径完全不含 versus，没有回调，一条 record 就是这一局的完整快照
（「这局跑的是哪份代码」在行里，不用 join，也不会被后来的提交改变）。

---

## 五、依赖方向

```
api/app.py        ──► core, dispatch, versus      （组装点，唯一同时 import 三者）
scheduler.py      ──► dispatch, versus, core      （组装点）

dispatch/*        ──► core.db, core.packs          ✅
dispatch/*        ──► versus                       ❌ 零 import
versus/*          ──► dispatch.record, core.db     ✅
core/*            ──► 谁都不                        ✅
```

**dispatch 把 results 交给题型，但不认识题型。** `/result` 里有三个注册表查询：

```python
HANDLERS  = {"versus": settle.apply}      # 这个结果什么意思
ADVANCERS = {"versus": advance.on_result} # 这个 match 接下来做什么
gate      = 1                             # 原样转交，dispatch 不解释
```

`dispatch/api.py` 只写 `_handlers.get(kind)` / `_advancers.get(kind)`。没有静态 import，`grep versus src/heurena_server/dispatch/` 仍然零命中。

**`gate` 是一个标量，不是 `Config`。** dispatch 不需要知道服务器配置长什么样，它只是把一个数字转交给唯一理解它的人。

**两个注册表分开，不是同一个对象上的两个方法**：一个题型可能只结算、不推进（单次提交打分的题型就是），所以「没有 advancer」是正常状态，不是配置错误。

### 两条可以机械验证的规则

```
$ grep -rn "versus" src/heurena_server/core/ src/heurena_server/dispatch/
（只允许下面两个例外）

$ grep -rniE "opponent|verdict|rating|ladder|elo|match_id|player_a" \
      src/heurena_server/core/ src/heurena_server/dispatch/
（只允许 `RESERVED_NAMES`，其余为零命中）
```

**两个有意的例外**，都写在代码注释里：

| 位置 | 为什么必须留 |
|---|---|
| `core/schema.sql` 的 `CHECK (kind IN ('versus'))`、`core/packs.py` 的 `KNOWN_KINDS` | 「已知题型」是一个封闭集合。加题型时必须改这里——这正是它存在的意义，不是泄漏 |
| `core/packs.py` 的 `RESERVED_NAMES` 含 `player_a.py` / `player_b.py` | 它是**唯一**扫描题包全部文件的地方。删掉这两个名字，题包里的同名文件会在派发时被静默覆盖 |

`core/api.py` 曾经直接查 `rating_snapshots` 判断「题目是否结束」。那**不是**例外——已改成由调用方传入 `is_ended` 谓词（`api/app.py` 传 `versus.api.is_ended`），这正是组装点该做的事。

`dispatch/api.py` 和 `versus/*` 都 import `core.clock` 与 `core.errors`。这两个是允许的底层：时钟和错误形状对所有模块一样。

---

## 六、表归属

| 包 | 表 |
|---|---|
| `core` | `users` `invites` `sessions` `problems` `sandboxes` |
| `dispatch` | `records` `refusals` |
| `versus` | `submissions` `models` `matches` `versus_records` `ratings` `rating_snapshots`、`submission_stats` |

> **两处 2026-11-28 更正。** 本文前面把 `refusals` 写成 core 的、把 `models` 漏了。
> 以代码为准：`refusals` 在 `dispatch/schema.sql`（它回答的是 `/work` 的拒绝，
> 属于派发），`models` 在 `versus/schema.sql`。
>
> **`models` 就留在 versus**（台账 X10）：工程题不传二进制文件，没有第二个用家。
> 一处待修的是依赖方向而非表的位置——`dispatch/api.py:352` 读 `models` 是越界，
> 修法是把 `modelRef` 的计算还给题型的 resolver。

**同一个 SQLite 文件。** 数据耦合是允许的、单向的：

| 允许 | 例子 |
|---|---|
| versus 读 core 的表 | `problems.ends_at`（快照时机）、`problems.kind` |
| dispatch 读 core 的表 | `problems` 的预算字段（组装 `/work`） |
| **core 读别人的表** | **不允许** |
| **dispatch 读 versus 的表** | **不允许** —— ⚠️ **现在违反了**：`dispatch/api.py:352` 读 `models` |

> **机械检查的盲区。** §五 那条 `grep "versus"` 搜的是**词**，SQL 里写 `FROM models`
> 照样漏过。改成按表名检查：`dispatch/` 只允许出现 `records` / `refusals` /
> `problems` / `sandboxes` 四张表。修掉 `dispatch/api.py:352` 之后这条才成立。

---

## 七、明确不做

| 不做 | 为什么 |
|---|---|
| ~~题型插件注册表（`rules_for(kind)` 之类）~~ | ~~v1 只有一种题型。抽象一个不存在的第二实现，猜错的抽象比重码更难拆~~ → **2026-11-28 撤销**：第二个题型（工程题）已经立项（台账 X8），这个理由的前提没有了。**改为做**：题型是一个对象，带 `settle` / `advance` / `ended` / `resolve` / `routes` 五个方法 |
| `records` 里存 `match_id` / `player_a` / `verdict` / `rating_*` | 那是 versus 的表该有的东西 |
| 回调 / `configure(fill=...)` | 用「传内容」消掉了 |
| 用户侧端点碰 `records` | 没有任何一个需要 |

---

## 八、待定

| # | 问题 | 状态 |
|---|---|---|
| 1 | `records.files` 存内容还是 id | 已按「存内容」设计，见 §四；待你在数据模型中确认 |
| 2 | `versus_records` 是否还留 `submission_a/b` | 待定：内容已在 `records.files`，id 是否还有用 |
| 3 | `submissions` 是否拆成「历史」+「出战状态」两张表 | 待定 |
| 4 | `outcome` 存在哪 | 待定：`versus_records` 一列（`verdict` 生成列要求同表） |
