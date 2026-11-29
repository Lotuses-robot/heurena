# 规格：engineering 包

> 2026-11-29。批 6 的实现规格。**这是给实现者看的，精确到函数签名和 SQL。**
>
> 前置：`契约-工程题接口.md`（HTTP 形状和表结构）、`设计-题型事件与状态.md`（事件与状态）。
> 决议：台账 X8–X46。
>
> 本文件**不是**设计文档——设计已经定了。这里只写「怎么落地」，以及那些
> 写设计时还看不见、画到时才发现的细节。

---

## 零、包的形状

```
engineering/
├── __init__.py
├── schema.sql          engineering_submissions / _case_results / _final / _problem_state
├── schema.py           SCHEMA = (Path(__file__).parent / "schema.sql").read_text()
├── store.py            表操作：提交、逐例结果、两条榜、状态
├── judge.py            「一个提交 → N 条 record」的编排（X25 / X26）
├── settle.py           一条 record 回来 → 写一行 case_result → 可能推进提交
├── advance.py          一份提交评完了 → 建 system test 的 record / 冻结 final
├── api.py              用户 API（七个端点的实现）
├── routes.py           HTTP 路由（X12）
├── type.py             题型对象那一面：on_load / track_phases
└── resolve.py          record.files 的解析器（X11）
```

**`type.py` 和 `api.py` 分开**，和 versus 一样：时间回调不是用户 API。
versus 拆开后文件从 32 KB 变成 32 KB + 4 KB，不是因为代码变多，是因为
两件事本来就不该住在一个文件里。

**`routes.py` 从一开始就有。** versus 的路由住在 `api/app.py` 里是历史
遗留（X12），engineering 不重复那个错误。

---

## 一、表

### `engineering_submissions`

```sql
CREATE TABLE engineering_submissions (
  id            INTEGER PRIMARY KEY,
  user_id       INTEGER NOT NULL REFERENCES users(id),
  problem_id    TEXT    NOT NULL REFERENCES problems(id),
  track         TEXT    NOT NULL,
  code          TEXT    NOT NULL,
  code_hash     TEXT    NOT NULL,
  size_bytes    INTEGER NOT NULL,
  language      TEXT    NOT NULL,
  submitted_at  TEXT    NOT NULL,

  -- Contest evaluation. 'evaluating' until every seed has answered or the
  -- submission was found un-compilable.
  status        TEXT    NOT NULL,
  cases_done    INTEGER NOT NULL DEFAULT 0,
  cases_failed  INTEGER NOT NULL DEFAULT 0,
  score         INTEGER NOT NULL DEFAULT 0,   -- int64: 3000 x uint32 overflows int32

  -- System test. NULL until this turns out to be the last non-CE submission
  -- and the problem has ended (X23). 'pending' / 'running' / 'done'.
  st_status       TEXT,
  st_cases_done   INTEGER,
  st_cases_failed INTEGER,
  st_score        INTEGER,

  CHECK (status IN ('evaluating','done','compile_failed')),
  CHECK (st_status IS NULL OR st_status IN ('pending','running','done'))
);

CREATE INDEX engineering_submissions_by_user
  ON engineering_submissions(user_id, problem_id, track, submitted_at DESC);
CREATE INDEX engineering_submissions_by_problem
  ON engineering_submissions(problem_id, track, submitted_at DESC);
```

**没有 `is_active`，没有 `frozen_at`**（X9）。每一份都留着，每一份都评过。

**`status` 和 `st_status` 是两个独立的状态机。** 一份提交可以
`status='done'` 且 `st_status='running'`——赛中评完了，system test 正在跑。

**没有 `updated_at`。** 每次写都带 `WHERE status='evaluating'`，状态机
本身保证不会重复推进；加一个时间戳只能用来调试，而日志里已经有时间。

### `engineering_case_results`

```sql
CREATE TABLE engineering_case_results (
  submission_id INTEGER NOT NULL
                REFERENCES engineering_submissions(id) ON DELETE CASCADE,
  phase         TEXT    NOT NULL,      -- 'contest' / 'system'
  case_index    INTEGER NOT NULL,      -- index into the pack's seeds
  verdict       TEXT    NOT NULL,      -- 'ok' / 'failed'
  score         INTEGER NOT NULL,      -- 0 when failed
  CHECK (phase IN ('contest','system')),
  CHECK (verdict IN ('ok','failed')),
  PRIMARY KEY (submission_id, phase, case_index)
);
```

**`phase` 在键里**，所以赛中第 47 例和 system test 第 47 例是两行。
它们是不同的实例、不同的输入，合并才是错的。

**没有 `records.id` 列。** 一条 record 对应一个 case，但 record 会被回收
重派——同一个 case 可能跑两次。把 record id 存进来会让「这一例是哪条
record 跑的」变成一个会骗人的问题。要查就去 `records` 按
`problem_id + seed` 找，那是可复现的（X14 的种子固定）。

**`verdict` 只有两个值。** judge 回什么都是 `ok`（分数照收）或 `failed`
（0 分）。五种 verdict 是对战语义（X15）。

### `engineering_final`

```sql
CREATE TABLE engineering_final (
  problem_id    TEXT    NOT NULL REFERENCES problems(id),
  track         TEXT    NOT NULL,
  user_id       INTEGER NOT NULL REFERENCES users(id),
  rank          INTEGER NOT NULL,
  score         INTEGER NOT NULL,
  submission_id INTEGER NOT NULL REFERENCES engineering_submissions(id),
  cases_failed  INTEGER NOT NULL,
  frozen_at     TEXT    NOT NULL,
  PRIMARY KEY (problem_id, track, user_id)
);
```

**独立表，不是实时榜的视图**（契约 §十一）。`rank` 在这里是冻结时算好的，
不是查询时 `ROW_NUMBER()`——榜定稿后不该再变。

**没有 `cases_failed` 在实时榜的响应里？** 有的（契约 §六 的 `items[]`）。
但 `engineering_final` 要存它，因为 final 榜的实例数和实时榜不同。

### `engineering_problem_state`

```sql
CREATE TABLE engineering_problem_state (
  problem_id              TEXT PRIMARY KEY REFERENCES problems(id),
  phase                   TEXT NOT NULL,   -- 'ending' / 'ended'
  system_test_started_at  TEXT,
  system_test_done_at     TEXT,
  system_test_deadline_at TEXT,            -- X46: ends_at + timeoutMs
  CHECK (phase IN ('ending','ended'))
);
```

**没有行 = 赛中。** 这是 X29 的直接后果：状态存在，不推导。一行代表
「已经过了 `endsAt`」，`phase` 说收尾做到哪了。

**`system_test_deadline_at` 在启动时就写死**，不是每次算。
`systemTest.timeoutMs` 默认 6 小时（X46）。

---

## 二、评分的编排

### 一份提交 → N 条 record（X13 + X25 + X26）

```python
# engineering/judge.py
def create_records(cur, *, submission, pack, phase, seeds, now) -> list[int]:
    """One record per seed. The first seed is the compile probe (X25)."""
```

**X25 的编译探针**：先只建**一条** record（seeds[0]），它的 `settle` 回来
如果是 `compile_failed`，把这份提交标成 CE，其余 seeds 一个 record 都不建。

**为什么是一次提交只探一条，不是每条都探**：150 个实例各自编译一遍，
编译失效的选手要白占 150 次机器。探针省掉 149 次。

**但探针只在第一次提交时做。** 同一个人交了 20 次，每次都探——因为
每次代码可能不同，没法缓存。

**X26 的限流 N=4**：一份提交同时最多 4 条 record 在飞。写在
`engineering/judge.py`，**不改 `dispatch.claim`**：

```python
def top_up(cur, *, submission, pack, now) -> int:
    """Keep N records in flight for this submission. Returns how many to add."""
    cur.execute(
        "SELECT COUNT(*) FROM records"
        " WHERE problem_id=? AND state IN ('created','dispatched')"
        "   AND files LIKE ?",                 -- the submission id is in files
        (pack.id, f'%"submissionId": {submission.id}%'),
    )
```

**用 `files LIKE` 找 record 是脏的。** 正确的做法是给 `records` 加一列
`owner`，但那要动 dispatch 的表（X26 明说「一行不改」）。权衡：
`LIKE` 在一个题目的 records 上是索引扫描 + 字符串匹配，150 条的量级
可以接受。**写进注释，注明这是 X26 的代价，将来 `records` 加列时改掉。**

> 或者：工程题自己维护 `engineering_jobs(submission_id, record_id)` 的
> 映射表。这更干净，也不需要改 dispatch。**采用这个。**

```sql
CREATE TABLE engineering_jobs (
  submission_id INTEGER NOT NULL
                REFERENCES engineering_submissions(id) ON DELETE CASCADE,
  record_id     INTEGER NOT NULL UNIQUE REFERENCES records(id),
  case_index    INTEGER NOT NULL,
  phase         TEXT    NOT NULL,
  PRIMARY KEY (submission_id, phase, case_index)
);
```

**这张表解决三个问题**：
1. 限流查询（`COUNT(*) WHERE submission_id=? AND state IN (...)`）
2. 一份提交评完没有（`COUNT(*) = len(seeds)`）
3. `settle` 拿到 record_id 怎么知道是哪个 case（一次索引读）

**它是 `engineering_case_results` 的前身**：record 回来时，`settle` 从
`engineering_jobs` 查到 `case_index`，写 `engineering_case_results`，
删不删 `engineering_jobs` 都行——留着，它是「这条 record 属于谁」的唯一
记录，调试时有用。

### `settle` 的返回值

```python
# engineering/settle.py
def apply(cur, *, record_id: int, outcome: dict | None, now: str) -> None:
    """One case came back. Record it; then see whether the submission is done."""
```

`outcome` 是 judge 的返回（契约 §九）。它可能是：
- 合法：`{"score": int, "reason": str, "tags": [...]}`
- 缺失 / 格式错 → `UnusableOutcome`？**不。** 工程题的契约是「这一例按
  failed 记 0 分，不重试」（X27）。所以 `settle` **不抛 `UnusableOutcome`**，
  它自己把坏结果记成 `failed`。这和对战题不同，对 war 来说坏结果意味着
  「这一局没法判」，对工程题来说就是「这一例 0 分」。

**注意区分**：`ok:false`（judge 崩溃）走的是 `dispatch._failed`，**不调
handler**。所以 `settle` 只处理 `ok:true` 但 outcome 内容坏的情况。

### `advance.on_result`

```python
# engineering/advance.py
def on_result(cur, *, record_id: int, now: str, gate: int) -> None:
    """A case finished. Maybe more work is possible now."""
```

三件事：
1. 这份提交还有多少 case 没跑？→ `judge.top_up` 补到 N=4
2. 全跑完了吗？→ 标 `status='done'`，算总分
3. 是不是 system test 的 case？→ 走另一条路（`st_cases_done`）

**编译失败的处理**（X25）：第一条 record 回来是 `compile_failed` →
`status='compile_failed'`，删掉这本提交所有还没跑的 record（`state='created'`
的那些），把 `cases_done` 设成 1。**不建其余的。**

```sql
DELETE FROM records WHERE id IN (
  SELECT record_id FROM engineering_jobs
   WHERE submission_id=? AND phase='contest'
) AND state='created';
```

**只能删 `created`**，`dispatched` 的可能正在跑，删了会孤儿。

### 评分

```python
def total_score(cur, *, submission_id: int, phase: str) -> int:
    cur.execute(
        "SELECT COALESCE(SUM(score), 0) FROM engineering_case_results"
        " WHERE submission_id=? AND phase=?",
        (submission_id, phase),
    )
    return cur.fetchone()[0]
```

**每加一例就把 `score` 更新一次**，不等到全部跑完。原因：`mysubmission`
在 `evaluating` 时要显示部分和（契约 §二）。用 `SUM` 每次重算，150 行不是
问题，而且永远和明细一致。

---

## 三、榜单

### 实时榜

```python
def live_ladder(cur, *, problem_id: str, track: str) -> list[dict]:
    """Every player's last non-CE submission, ranked by score (X16)."""
    cur.execute("""
        SELECT s.user_id, s.score, s.id, s.submitted_at, s.language,
               s.code_hash, s.cases_failed
          FROM engineering_submissions s
          JOIN (
                SELECT user_id, MAX(id) AS last_id
                  FROM engineering_submissions
                 WHERE problem_id=? AND track=? AND status<>'compile_failed'
                 GROUP BY user_id
               ) last ON last.last_id = s.id
         ORDER BY s.score DESC
    """, (problem_id, track))
```

**`MAX(id)` 而不是 `MAX(submitted_at)`**：`id` 是唯一的，时间戳可能相同
（两个人同一秒交）。AHC 用「一番最後」，「最后」在数据库里的确定定义是
主键。

**`status<>'compile_failed'` 过滤在子查询里**：CE 的人不是 0 分，是没交上
（契约 §六）。但注意——如果一个人的**所有**提交都是 CE，那个子查询里就没有
他的行，他不上榜。正确。

**同分同名次**：`score DESC` 排序后，`rank` 由遍历时比较前一行算：

```python
rank = 0
previous = None
for i, row in enumerate(rows, start=1):
    if row["score"] != previous:
        rank = i
        previous = row["score"]
    row["rank"] = rank
```

**不是 `ROW_NUMBER()`。** SQL 的 `RANK()` 能做，但 Python 里三行更清楚，
而且和 versus 的实现方式一致。

### final 榜

system test 跑完后：

```python
def freeze_final(cur, *, problem_id: str, track: str, now: str) -> int:
    """Copy the last non-CE submissions' system-test scores into
    `engineering_final`, ranked."""
```

**谁进 final 榜**：system test 跑过的那些（`st_status='done'`）。没跑过的
不出现——他可能是 CE（没资格，X16），也可能是赛后提交（X19 明了不进 final）。

**live 和 final 的实例数不同**，所以 `engineering_final.score` 和
`engineering_submissions.score` 是两个量纲。这就是它们分表的理由。

---

## 四、七个端点

按契约 §一。每个函数的签名：

```python
# engineering/api.py
def get_my_submission(cur, *, user_id, problem_id, track) -> dict | None
def submit(cur, *, user_id, problem_id, track, code, language, now) -> dict
def list_submissions(cur, *, user_id, problem_id, track) -> dict
def get_submission(cur, *, viewer_id, user_id, problem_id, track, sid) -> dict
def ladder(cur, *, user_id, problem_id, track) -> dict
def final_ladder(cur, *, user_id, problem_id, track) -> dict
def system_test_status(cur, *, problem_id, track) -> dict
```

**`viewer_id` 和 `user_id` 分开**：`get_submission` 的逐例明细只有本人可见
（X24），所以它需要知道「看的人是谁」和「这份是谁的」。

### `submit` 的两个闸门

```python
# 409 evaluation_in_progress (X21)
cur.execute(
    "SELECT id, cases_done FROM engineering_submissions"
    " WHERE user_id=? AND problem_id=? AND track=? AND status='evaluating'",
    ...)
if row: raise ApiError(409, "evaluation_in_progress", ...)

# 409 code_unchanged
cur.execute(
    "SELECT code_hash FROM engineering_submissions"
    " WHERE user_id=? AND problem_id=? AND track=?"
    " ORDER BY id DESC LIMIT 1", ...)
if same: raise ApiError(409, "code_unchanged", ...)
```

**`code_unchanged` 比较的是最后一次提交，包括 CE 的那次。** 一个人交了
一份编译不过的代码，再交同样的，应该 409 而不是重新编译。

**`endsAt` 之后仍然接受提交**（X19）。检查只到 `problem_not_started` 为止。

### 逐例明细的可见性

```python
def get_submission(cur, *, viewer_id, owner_id, ...):
    payload = { ... 公开字段 ... }
    if viewer_id == owner_id:
        payload["cases"] = _case_rows(cur, submission_id, phase="contest")
    return payload
```

**`compileError` 也只给本人。** 编译错误里可能有选手的代码片段——
编译器会回显出错的源码行。契约 §五 没写这条，实现时发现了，**按 X24 的
同一条理由处理**。

---

## 五、system test 的执行

```python
# engineering/type.py
def on_load(cur, *, pack, now: str) -> None:
    events.at(when=pack.ends_at, problem_id=pack.id, callback=on_end)


def on_end(cur, *, problem_id: str, now: str) -> bool:
    row = _state(cur, problem_id)
    if row is None:
        _start_system_test(cur, problem_id=problem_id, now=now)
        return False
    if row["phase"] == "ended":
        return True                        # already finished
    if _system_test_done(cur, problem_id):
        _finish(cur, problem_id=problem_id, now=now)
        return True
    if now >= row["system_test_deadline_at"]:
        _finish_early(cur, problem_id=problem_id, now=now)   # X46
        return True
    return False
```

### `_start_system_test` 的两件事必须同一事务（X41）

```python
def _start_system_test(cur, *, problem_id, now):
    deadline = clock.plus(now, seconds=pack.system_test_timeout_seconds)
    # 1. the marker
    cur.execute(
        "INSERT INTO engineering_problem_state"
        " (problem_id, phase, system_test_started_at, system_test_deadline_at)"
        " VALUES (?, 'ending', ?, ?)", (problem_id, now, deadline))
    # 2. the work
    for submission in _last_non_ce_per_player(cur, problem_id):
        _create_system_records(cur, submission=submission, now=now)
```

**这是重启安全的全部依据。** `_state` 有行 = 已经启动过，不会再建一次。
如果先建 record 再写行（或者行在另一个事务里），重启就会重复派发 3000 例。

### `_finish`

```python
def _finish(cur, *, problem_id, now):
    for track in _track_ids(cur, problem_id):
        freeze_final(cur, problem_id=problem_id, track=track, now=now)
    cur.execute(
        "UPDATE engineering_problem_state SET phase='ended',"
        " system_test_done_at=? WHERE problem_id=?", (now, problem_id))
```

**先冻结再改 phase**：如果反过来，`phase='ended'` 但 final 表是空的，
前端会看到「已结束」和一个空榜。反过来则最坏是「还在 ending」但榜已经
有数据了——那是更好的失败模式。

### 超时收尾（X46）

```python
def _finish_early(cur, *, problem_id, now):
    """The deadline passed with cases still running. Freeze what we have."""
    cur.execute(
        "UPDATE engineering_submissions SET st_status='done'"
        " WHERE problem_id=? AND st_status IN ('pending','running')",
        (problem_id,))
    _finish(cur, problem_id=problem_id, now=now)
```

**没跑完的 case 按「没有结果」处理**，不进 `engineering_case_results`。
它们的分数就是缺失——不是 0 分，是不存在。

---

## 六、解析器（X11）

```python
# engineering/resolve.py
def resolve_files(cur, files: dict) -> dict:
    """`{"main.py": {"submissionId": 42}}` -> the `/work` players block."""
```

契约 §十 定的题包没有 `player_a/b` 的概念——工程题是单人的。但 `dispatch`
的 `/work` 契约要求 `players` 块（`{"a": {...}}`），因为驱动是按「最多的
那个题型」设计的。

**两条路，选存引用那条：**

| 方案 | 做法 | 代价 |
|---|---|---|
| 字面代码 | `files={"main.py": "<源码>"}`，复用 `dispatch._literal_players` | 不写解析器，但 150 条 record 各存一份同样的文本 |
| **存引用** | `files={"main.py": {"submissionId": 42}}` + 一个解析器 | 写 20 行解析器，record 只存一个 id |

**选存引用。** 理由不是省空间（150 × 20 KB = 3 MB，可以接受），是**和
versus 的 L63 保持一致**：`records` 存引用，代码在提交表里，只有一份。
两个题型用两种模型，会让 `dispatch` 的 `files` 字段有两种含义。

```python
# engineering/resolve.py
def resolve_files(cur, files: dict) -> dict:
    """Turn `{"main.py": {"submissionId": 42}}` into the `/work` players block.

    Named `main.<ext>` rather than `player_a.<ext>`: engineering has one
    player, and pretending it has sides would carry versus's vocabulary into
    a problem type that has no sides. The result still uses side `a`, because
    that is what the driver's contract calls a single player.
    """
```

**`versus.resolve_files` 认 `player_a`/`player_b`；engineering 认 `main`。**
两者都返回 `{"a": {...}}` 给 dispatch，dispatch 不知道区别——这正是
X11「解析器按题型分」要的那道缝。

### 注册表

```python
# api/app.py —— 批 4 之后
dispatch_api.configure(
    handlers={"versus": settle.apply, "engineering": engineering_settle.apply},
    advancers={"versus": versus_advance.on_result,
               "engineering": engineering_advance.on_result},
    resolvers={"versus": versus_api.resolve_files,
               "engineering": engineering_resolve.resolve_files},
    ...
)
```

`dispatch/api.py` 的 `work()` 从 `_resolvers` 按 kind 取。**这是批 4 的
职责**，engineering 只提供函数。

---

## 七、加载时的校验（checkpack，批 5c 已完成）

engineering 的题包在加载时还要检查几件事，它们**不是** checkpack 的职责
（checkpack 是给作者用的离线工具），而是 `load_pack` 的：

| 检查 | 为什么 |
|---|---|
| `seeds` 非空 | 空的话一份提交建 0 条 record，永远 `evaluating` |
| `systemTest.seeds` 如果存在，非空 | 同上 |
| `tracks` 恰好一条 | X20：工程题只有一条正式赛道 |

**最后一条要仔细。** `MAX_TRACKS = 4` 是全局的；工程题的限制更紧。
放在 `packs.load_pack` 的 `kind` 分支里，不是 checkpack 里——因为服务器
启动也要拒绝它，不只是作者的工具。

---

## 八、测试

| 文件 | 测什么 |
|---|---|
| `test_engineering_judge.py` | 一份提交 → N 条 record；编译探针；N=4 限流 |
| `test_engineering_settle.py` | 一例回来 → 一行 case_result；总分；CE 传播 |
| `test_engineering_advance.py` | 提交评完 → status='done'；system test 的 case 走另一条路 |
| `test_engineering_ladder.py` | 实时榜（最后一份非 CE）；同分同名次；CE 全灭不上榜 |
| `test_engineering_final.py` | 冻结；rank 固定；system test 的分数不是赛中分 |
| `test_engineering_routes.py` | 七个端点的形状和错误码 |
| `test_engineering_type.py` | `on_end` 的状态机；重启不重复启动（X41）；超时收尾（X46） |

**必须有的三个「真实数据」测试**：
1. 重启后 `on_end` 不重复建 record（用同一个 in-memory 库，调两次
   `on_load` + `on_end`）
2. 一个人交 3 份，实时榜只显示最后一份
3. 一个 CE 提交不影响前一份在榜上

---

## 九、不做的事

| 不做 | 为什么 |
|---|---|
| `engineering_submissions.track` 做多赛道 | X20：一条正式赛道。列留着是为了和 versus 同构，查询时恒等于那一条 |
| rating / Elo | X17 |
| 相对分 | X18 |
| 只赛不榜的「练习模式」 | X20：提交即参与 |
| 提交携带二进制 | X10 |
| 逐例明细给非本人 | X24 |
| 失败重试 | X27 |
| `cases` 字段在题包里 | X28 |
