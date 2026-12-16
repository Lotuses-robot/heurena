# Server 模块划分

> 四个包、它们各自的表、唯一的接口和仅有的接缝。
>
> **本文取代 `server-架构设计.md` §五（模块划分）与 §六（请求路径）。**
> 其余章节仍然有效。数据表形状见 `server-数据模型.md`。

---

## 零、为什么拆成四个包

平台做一件原子的事：

> 把代码交给题包 → 派发给判题机 → 拿回结果 → 记下来。

这句子里的每一段都只依赖「评测」这个原语，**不依赖题目类型**。而对战题需要的东西
（对手、天梯、rating、10 局一次）全部在这句原子操作**之外**；工程题需要的是另一套
（提交即评测、固定实例集打分、系统测试）。两套题型各自独占一层。

所以：

| 包 | 管什么 | 认不认识对战 | 认不认识工程 |
|---|---|---|---|
| `core/` | 账号、题目、题包文件、判题机身份、时间事件 | 不认识 | 不认识 |
| `dispatch/` | `records` 与派发状态机、两个判题机端点 | 不认识 | 不认识 |
| `versus/` | 对战题的全部：规则、表、推进、结算、用户端点 | 就是它 | 不认识 |
| `engineering/` | 工程题的全部：提交、评测、系统测试、结算、用户端点 | 可以看它 | 就是它 |

`engineering/` 依赖 `versus`（复用 `records`、`problems` 的查询约定），反向不成立；
两个题型在 `core` 与 `dispatch` 眼里是同一种东西——一个带 `settle` / `advance` /
`routes` 的类型对象，通过注册表接进来（见 §五）。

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
│   ├── events.py         题型的时间事件（见 §三.4）；core 唯一知道的题型概念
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
│   ├── type.py           题型对象：注册事件、回答每赛道阶段
│   ├── routes.py         HTTP 端点注册
│   └── api.py            tracks / submission / match / ladder / games
│
├── engineering/
│   ├── schema.sql        6 张表（submissions / case_results / submission_stats / final / problem_state / jobs）
│   ├── judge.py          把评测包成 record、并发上限、探测
│   ├── advance.py        结果到达后开下一个 case、收尾
│   ├── settle.py         一例结果 → case 行、合计、系统测试批次
│   ├── type.py           题型对象：注册 ends_at 系统测试、回答阶段
│   ├── routes.py         工程题端点注册
│   └── api.py            提交 / 详情 / 榜 / 系统测试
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

claim(cur, token: str, *_rest) -> Record | None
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

注册表有三条映射，都在 `api/app.py` 的 `dispatch_api.configure` 里：

```python
handlers  = {"versus": versus.settle.apply,       "engineering": engineering.settle.apply}
advancers = {"versus": versus.advance.on_result,  "engineering": engineering.advance.on_result}
gate      = 1        # 原样转交，dispatch 不解释
```

未知 kind → 回 500 `internal_error`，日志写清 kind。那是 app.py 漏注册，属于配置错误。

### 3.1a `/api/sandbox/ready` —— 只动 records，不经过题型

```
POST /api/sandbox/ready                        dispatch/api.py
  ├── Bearer 认证
  ├── key 不是当前派发 → 409 key_expired
  └── 是当前派发 → 读题包的评测总期限 evaluationMs
                  records.reanchor(cur, key, now, deadline)
                  200 {"ok": true, "startedAt": now}
```

**没有题型 handler、没有 advancer。** 就绪不结算任何东西，它只把这次派发的起点与
key 期限搬到此刻，所以 `dispatch` 不需要知道这是哪一种题——只需要题包的总期限。
新时刻走应答体，`Date` 仍是 `/work` 派单时刻的专用通道。

### 3.2 `/api/sandbox/work` —— 不经过 versus

```
GET /api/sandbox/work                          dispatch/api.py
  ├── Bearer 认证
  ├── r = records.claim(cur, token)（初值期限 = 下放 120s + 上传 60s）
  ├── 没抢到 → 204（挂满 30 秒）
  └── 抢到   → 读题包：
                 evaluationWallMs = 题包 limits.evaluationMs + 外加收尾余量（5%，下限 2s）
                 judgeWallMs = 题包 limits.evaluationMs（声明值原值）
                 judge.files = 题包入口 + resources + heurena.json
                 players = resolver(record.files)（或字面量）
                 models = 模型清单（hash + bytes）
                 limits = 题包四个玩家限额
                 judgeMemMb / maxPlayers = record.players
                 records.deadline_at = 下放 120s + evaluationWallMs + 上传 60s
                 Date 头 = record.dispatched_at
```

新总期限契约的字段与常量定义见 `api.md` §9，不在本文复述。

**`/work` 不需要 versus。** `record.files` 里已经是选手代码引用，`record.players` 里已经是玩家数。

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
_step("reclaim",   records.reclaim_expired)          # 超时的评测回池子
_fire_events(moment)                                  # 时间事件，每个事件一个事务（见 §3.4）
_step("advance",   versus.advance.run)                # 兜底：补上事件路径漏掉的
_step("sessions",  accounts.cleanup_sessions)
```

分开的理由：以前这些共用一个事务，vs. 抛异常会连带回滚 `reclaim_expired`。详见 `server-架构设计.md` §3.2–3.3。

启动时额外一次：

```python
dispatch.record.invalidate_all_on_restart(cur)     # 见数据模型 §4.5
```

### 3.4 `core/events.py` —— 时间事件，core 唯一知道的题型概念

题型有两类时间行为是 core 自己要触发的：**对战题在 `ends_at` 冻结榜单**，
**工程题在 `ends_at` 开始系统测试**。core 不能认识其中任何一个，所以它只知道
两件事——「什么时候」和「到时叫谁」：

```python
# 题型在 on_load 里注册（加载即注册，内存里）
versus:      events.at(when=ends_at, callback=freeze_ladder)   # 一次做完，返回 True
engineering: events.at(when=ends_at, callback=run_system_test) # 跑几小时，返回 False 直到完成
```

回调返回 `True` 表示做完、事件可以丢弃；返回 `False` 表示「还没完，下一次 tick 再问」。
工程题的系统测试要跑数小时，靠这个返回值续命，而不是在自己内部再排一次调度。

**每个事件一个事务**（§3.3 的 `_fire_events`）：工程题的系统测试抛异常，不能回滚
对战题同一刻已经提交的冻结，也不能让下一 tick 停止重试。排序键是 `(when, seq)`，
不是回调本身——同一题目同一时刻挂两个事件是正常的（冻结榜 + 发布最终榜）。

`events.py` 也回答「每条赛道现在是什么阶段」（`track_phases`）：纯时钟算术的
`upcoming` 由 core 自己答，之后交给题型的 `track_phases`，再由 core 折成一个题目
级的词（`summarise`）。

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
api/app.py        ──► core, dispatch, versus, engineering   （组装点，唯一同时 import 四者）
scheduler.py      ──► dispatch, versus, engineering, core   （组装点）

dispatch/*        ──► core.db, core.packs          ✅
dispatch/*        ──► versus / engineering         ❌ 零 import
versus/*          ──► dispatch.record, core.db     ✅
versus/*          ──► engineering                  ❌ 零 import
engineering/*     ──► dispatch.record, versus, core ✅（只看 versus 的查询约定，不改它的表）
core/*            ──► 谁都不                        ✅
```

**dispatch 把 results 交给题型，但不认识题型。** `/result` 里有三条注册表查询：

```python
handlers  = {"versus": settle.apply,      "engineering": engineering.settle.apply}
advancers = {"versus": advance.on_result, "engineering": engineering.advance.on_result}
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
| `engineering` | `engineering_submissions` `engineering_case_results` `engineering_final` `engineering_problem_state` `engineering_jobs` `engineering_submission_stats` |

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
| `records` 里存 `match_id` / `player_a` / `verdict` / `rating_*` | 那是 versus 的表该有的东西 |
| 回调 / `configure(fill=...)` | 用「传内容」消掉了 |
| 用户侧端点碰 `records` | 没有任何一个需要 |
| `core/` 或 `dispatch/` 静态 import 某个题型 | 题型经由注册表接入，见 §三、§五 |

---

## 八、题型对象

一个题型是一个对象，由组装点在 `api/app.py` 里构造，按四个接缝分别注册：

| 接缝 | 谁拥有 | 题型提供什么 |
|---|---|---|
| 结果语义 | `dispatch` 的 `handlers` | `settle.apply(cur, *, record_id, outcome, now)` |
| 结果之后做什么 | `dispatch` 的 `advancers` | `advance.on_result(cur, *, record_id, now, gate)` |
| HTTP 端点 | 自己的 `routes.py` | `register(app, ...)` |
| 时间事件 + 每条赛道的阶段 | `core/events.py` | `on_load` 与 `track_phases` |

**没有 `resolvers` 注册表**：`/work` 从 record 的文件名形状判断该用哪个解析器
（对战题的 `player_a.py` / `player_b.py` 与工程题的 `main.*` 互不相交），
这个判断写在 `dispatch/api.py` 一处，不需要题型再注册一次「我是谁」。
