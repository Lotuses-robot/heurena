# Server 数据模型

> 2026-11-19。Server 持久层的全部表、字段、索引，以及每个选择背后的理由。
>
> **这是现状文档**：表形状以代码为准（各自的 `schema.sql`），本文解释为什么长这样。
> 执行层契约：`heurena-sandbox/docs/协议设计.md`（另一个仓库）。

---

## 零、一张图：数据怎么连

```
users ─┬─ sessions           登录凭据
       │
       ├─ submissions        「一份代码」= id + user + problem + track + code
       │     └─ submission_stats   这份代码的战绩（按 tag 计数）
       │
       ├─ ratings            这个人在这一题这一赛道的分（L1：分属于人）
       │
       ├─ matches            这个人发起的一次 10 局挑战
       │     └─ versus_records      一局：双方、胜负、双方赛前赛后分
       │            └─ records      派发状态（dispatch 的地盘）
       │
       ├─ rating_snapshots   赛道结束时冻的那张榜
       └─ player_tags        ← 已删除（L64 换成 submission_stats）

problems ── 题包（judge.py / renju.py / view.js / statement.md）
```

**三条线索要不要混：**

| 概念 | 属于谁 | 存在哪 | 会不会变 |
|---|---|---|---|
| **rating** | 人 | `ratings` | 每局变，换代码不变（L1、L8） |
| **战绩** | 代码 | `submission_stats` | 累积，不重算 |
| **标签** | 代码 | `submission_stats` 同一张表 | 同上，词汇由题包定 |

## 零·补、为什么战绩属于代码

`rating` 属于人是老决定的（L1）。但「这份代码赢了多少」是另一个问题——
一个人换了五次代码，他的 500 局是五份代码混着的，看不出哪份强。

所以 L64 把统计从 `(user, problem, track, tag)` 改成 `(submission_id, tag)`：

```
bob 的历史     = SUM(他所有 submission 的计数)
bob 这份代码   = 单个 submission 的计数
```

榜单同时给两个（`total` 和 `current`），因为「我多少分」和「我这份代码怎么样」
是两个都会被问的问题。

## 零、两条贯穿全文的原则

这个模型按两条原则组织，后面每一处删减都是它们的结果。

**原则一：一个真相。**
同一个事实只存在一个地方。算得出来的不存，存了的只有一条写入路径。

具体表现：

| 不存 | 因为 |
|---|---|
| 「这道题已结束」 | 看 `rating_snapshots` 里有没有这题的行 |
| 「这个人被冻结了」 | 看激活的 `submissions` 行上有没有 `frozen_at` |
| 「我赢了还是输了」 | 从 `versus_records` 的双方和 `verdict` 算 |
| 「我这局涨了多少分」 | 存了 `rating_before` / `rating_after`，差值是减法 |
| 「这个 match 打了几局」 | `COUNT` 出来的 |
| 「这个人一共打了多少局」 | 同上 |

**原则二：形状相同的合在一起，形状不同的分开。**
什么算「形状相同」，要看到底是谁在用它：

| 数据 | 谁用 | 各题型是否相同 | 放哪 |
|---|---|---|---|
| 派发状态（`state`、`key`、`deadline_at`） | 平台和判题机 | **相同** | `records`，一张表覆盖所有题型 |
| 对局数据（参与方、胜负、rating） | 对战逻辑 | **不同** | `versus_records`，每种题型一张子表 |

**这不是「按归属拆表」。** 拆表的依据是**形状**，不是**概念归属**：`outcome` 属于题目、`state` 属于平台，但它们在同一个题型里形状固定、总是一起被读，所以留在一张表。而「单次运行题」根本没有参与方——那才是真正不同的形状。

拆表的代价是真实的，写在 §六 I4 / I14：跨表不变量不能再靠数据库 CHECK 保证，只能靠事务和测试。

---

## 一、表清单

**表的归属跟着模块走**（见 `server-模块划分.md` §六）。

| 包 | 表 | 一行是什么 |
|---|---|---|
| `core` | `users` | 一个账号 |
| | `invites` | 一个一次性邀请码 |
| | `sessions` | 一个浏览器登录态 |
| | `problems` | 一道题（= 磁盘上一个目录） |
| | `sandboxes` | 一台判题机 |
| `dispatch` | `records` | 一次派发 |
| | `refusals` | 一台判题机拒收过一次评测 |
| `versus` | `submissions` | 一次提交；一人一题一赛道只有一条激活 |
| | `models` | 一份 `model.bin`（按内容哈希去重） |
| | `matches` | 一次「我要打 10 局」的申请 |
| | `versus_records` | 一局的对局数据 |
| | `ratings` | 一个人在一道题的一条赛道上的 rating |
| | `rating_snapshots` | 每条赛道结束那一刻的榜单副本 |
| | `submission_stats` | 一个提交的对局统计（胜负与违规计数） |
| `engineering` | `engineering_submissions` | 一次工程题提交；每份都被保留和评测，不在榜上的靠查询筛 |
| | `engineering_case_results` | 一例的结果（contest / system 两相分开存） |
| | `engineering_final` | 系统测试结束那一刻的最终榜副本 |
| | `engineering_problem_state` | 工程题下沉到系统测试后的阶段 |
| | `engineering_jobs` | 哪条 record 在跑哪个提交的哪一例 |
| | `engineering_submission_stats` | 一个提交按阶段计数的标签词 |

**工程题的表都在 `engineering/schema.sql`，都引用 `problems(id)` / `users(id)` /
`records(id)`**，而 core / dispatch / versus 不引用它们（`server-模块划分.md` §五）。
`engineering_submissions` 没有 `is_active` / `frozen_at`——那是对战题的概念；
工程题的「哪份在榜上」是「每人每赛道最新一份非编译失败的提交」这个查询，
不是一列（X9 / X16）。

**工程题的状态词表**（`engineering/schema.sql`）：

- `engineering_submissions.status`：`evaluating` / `done` / `compile_failed` / `evaluation_failed`。`evaluation_failed` 是终态：竞赛中的某例评测失败（平台或题包故障，不是选手失败）时进入，不进实时榜，`current_submission`、`last_non_ce_per_player` 和 final 榜成员筛选都跳过它，作者此前有效的提交继续保留。
- `engineering_case_results.verdict`：`ok` / `failed` / `evaluation_failed`。`failed` 是选手这一例 0 分；`evaluation_failed` 是评测失败，落 `score=0` 但不计入求和、不增加 `cases_done` / `cases_failed` 计数、不重测。
- `engineering_submissions.st_status` 仍是 `pending` / `running` / `done`。系统测试跑到自然完成，`st_status='done'` 只在整批每例都有 `ok`/`failed` 结果且没有 `evaluation_failed` 时写入；带评测失败或缺例的提交停在未完成状态，不进 final 榜。
- `engineering_problem_state` 只有 `phase`（`ending` / `ended`）与两个时间列；没有截止列。题目停在 `ending` 直到 `_system_test_done` 转真；卡住由站长按 L20 人工处理。

**迁移 013**（`migrations/013_evaluation_failed.sql`，v12 → v13）由三处表重建组成：两个 CHECK 扩值（上述 `status` / `verdict` 新增 `evaluation_failed`）、`engineering_problem_state` 删除 `system_test_deadline_at` 列。SQLite 不能原地修改 CHECK，因此按 012 的先例重建三张表并重放已有行；外键在整个迁移期间关闭，结束后 `PRAGMA foreign_key_check` 验证无悬空引用。

**`records.files` 存代码内容，不存 id。** 理由见 `server-模块划分.md` §四：这样 `/api/sandbox/work` 不需要读 `versus` 的表，也没有回调。

**`records.players` 是这一局的并发玩家上限**（S58 的 `maxPlayers`）。建局时由题型填入，`versus` 填 2。和 `files` 同一个模式——**建局那一刻题型决定的东西写进 record，派发时 dispatch 只读自己的表**。

**`versus_records` 不再存 `submission_a` / `submission_b`。** 「这一局用的是哪份提交」已经由 `records.files` 的内容决定——`submissions` 是不可变的历史，按 `user_id + problem_id + code` 就能反查出是哪一行。存 id 是同一事实的第二份拷贝。

**建 record 时 versus 把代码内容和玩家数传进来**（`server-模块划分.md` §四）：

```python
records.create(
    cur,
    problem_id=problem.id,
    seed=secrets.token_hex(16),
    players=versus.rules.PLAYERS,
    files={
        "player_a.py": roster_code(player_a),
        "player_b.py": roster_code(player_b),
    },
)
```

**`records` 里没有一个对战字段**——它只有派发状态（`state` / `key` / `deadline_at`）、`seed`、和 `files`（这一局要用哪些代码，内容直接存在里面）。这样 `dispatch/` 不需要 import `versus/`。

### 术语

四个容易混的词，本文固定用法：

| 词 | 指什么 |
|---|---|
| **session** | 登录态。一行 = 一个浏览器 |
| **match** | 一次「我要打 10 局」的申请 |
| **record** | 一次派发 = 一局。`records` 表的一行 |
| **versus_record** | 对战题专属的对局数据。`versus_records` 表的一行 |

执行层协议里的 `evaluationId` 对应本文的 `records.id`。

### `submissions` 为什么在 versus 里

它有 `is_active` 和 `frozen_at` 两个列，两个都是对战语义：

- **`is_active`**：「一人一份出战代码」（L2）。单次运行题可以交很多份、各自评分，没有「出战」这个概念。
- **`frozen_at`**：违规冻结（L22）。

所以整张表放在 `versus/`。第二个题型（工程题）真的出现时，它需要「存代码」但不要
「出战」——于是它有了自己的 `engineering_submissions`，而不是复用这张表。

---

## 二、建表语句

时间统一用 **ISO-8601 的 UTC 文本**，例如 `2026-11-19T08:30:00Z`。理由：SQLite 没有日期类型；这种格式按字符串比较就等于按时间比较；而且按 L12/L31，组织者会直接改数据库，可读性比整数时间戳重要。

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
```

### 2.1 账号

```sql
CREATE TABLE users (
  id            INTEGER PRIMARY KEY,
  username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,               -- scrypt: hex(salt)$hex(hash)
  is_admin      INTEGER NOT NULL DEFAULT 0,  -- L29 只有一个管理员
  created_at    TEXT NOT NULL
);

CREATE TABLE invites (
  code       TEXT PRIMARY KEY,               -- 20 位小写字母 + 数字
  created_at TEXT NOT NULL,
  used_by    INTEGER REFERENCES users(id),
  used_at    TEXT
);

CREATE TABLE sessions (                      -- 登录态，不是对局
  token_hash   TEXT PRIMARY KEY,             -- SHA-256(cookie 值)
  user_id      INTEGER NOT NULL REFERENCES users(id),
  created_at   TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,                -- 每次访问续期
  expires_at   TEXT NOT NULL                 -- 30 天
);
```

**为什么 token 只存 SHA-256**：库文件被看到（备份泄漏、误发、直接打开查数据）不等于能登录。判题机的 token 同样处理。

**为什么登录态单独一张表而不是塞进 `users`**：一个人可以同时在多个浏览器登录，而 `users` 一行只能放一个 token。

### 2.2 题目与提交

```sql
CREATE TABLE problems (
  id                    TEXT PRIMARY KEY,    -- 目录名，^[A-Za-z0-9_-]{1,64}$
  title                 TEXT NOT NULL,
  kind                  TEXT NOT NULL,       -- N5：题目类型，v1 只有 'versus'
  statement_path        TEXT NOT NULL,       -- 相对题目目录
  judge_path            TEXT NOT NULL,       -- entry，如 judge.py
  starts_at             TEXT NOT NULL,
  ends_at               TEXT NOT NULL,       -- L15 写下就不能改
  total_memory_mb       INTEGER NOT NULL,    -- E11a，原样传给判题机
  tracks                TEXT NOT NULL DEFAULT
                          '[{"id":"main","name":"默认"}]',
                                             -- L48；JSON 数组，写入后不修改
  fingerprint           TEXT NOT NULL,       -- 全目录文件的汇总 SHA-256
  loaded_at             TEXT NOT NULL,
  CHECK (kind IN ('versus'))                 -- 加新类型时这里要一起改
);

CREATE TABLE submissions (
  id           INTEGER PRIMARY KEY,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  problem_id   TEXT    NOT NULL REFERENCES problems(id),
  track        TEXT    NOT NULL DEFAULT 'main',  -- L48
  code         TEXT    NOT NULL,             -- 单个 .py 文件，≤ 256 KB
  code_hash    TEXT,                         -- sha256(code)，见下（L67）
  size_bytes   INTEGER,                      -- UTF-8 字节数，见下（L67）
  submitted_at TEXT    NOT NULL,
  is_active    INTEGER NOT NULL DEFAULT 1,
  frozen_at    TEXT                          -- L22；重新提交即解冻（只解这条赛道）
);

CREATE TABLE ratings (
  user_id     INTEGER NOT NULL REFERENCES users(id),
  problem_id  TEXT    NOT NULL REFERENCES problems(id),
  track       TEXT    NOT NULL DEFAULT 'main',   -- L48
  value       INTEGER NOT NULL DEFAULT 1500, -- L6
  updated_at  TEXT    NOT NULL,
  PRIMARY KEY (user_id, problem_id, track)
);
```

**`tracks` 是这道题的赛道列表。** 每条赛道是一个独立竞赛（L48）：自己的提交、rating、候选池、匹配和榜单，共用题面、judge 和起止时间。题包不写 `tracks` 就只有一条 `main`，行为与 v1 完全一致。

**赛道是「题 + 赛道」这个键的一部分。** 下面五张表里，凡是原来「每题唯一」的东西都变成「每题每赛道唯一」：`submissions` 的激活提交、`ratings` 的一行、`matches` 的进行中 match、`rating_snapshots` 的一行。`versus_records` 和 `records` **不加列**——一局属于哪个赛道由它的 `match_id` 决定，执行层不需要知道赛道存在。

**`problems` 是磁盘目录的镜像。** 启动时扫描目录、校验、算指纹、写进这张表。指纹变了**允许加载，记警告日志**——只有 `endsAt` 变了才拒绝（L15）。加载规则见 `docs/出题教程.md` 与 `server/src/heurena_server/core/packs.py`。

**`kind` 是题目类型，不是可有可无的标签。** v1 只有 `'versus'`（对战），但它是**表结构的前提条件**：

| 对战题（v1 唯一支持） | 以后可能的其他类型 |
|---|---|
| 一局两方，各一份代码 | 单人提交 → 一个分数（AHC 那种，X1a 暂缓） |
| `versus_records.player_a` / `player_b` 两个外键 | 需要不同的行结构 |
| `matches.games_target = 10` | 可能一次提交、多次评测 |
| rating 是人对人 | 可能根本不需要 rating |
| `verdict` 五个值 | 可能是「分数」而不是「谁赢」 |

**所以 `versus_records` / `matches` / `ratings` 这三张表是「对战题」的表。** 加一种非对战类型时，不能指望复用它们——它有自己的子表。`problems.kind` 就是那道分界线。

**`records` 本身是题型无关的**：它只有派发层字段（`state`、`key`、`deadline_at`、`seed`），所有题型都要派发。

**CHECK 约束里只列了 `'versus'`**：加新类型时，这条约束和 §2.4 那一节要一起改。这是有意的——它强迫加类型的人先想清楚「这个类型的对局数据长什么样」。

`json` 那种「用一个 JSON 列存所有类型的数据」的做法在这里不适用：`records` / `versus_records` 的字段被大量查询和约束依赖（`state`、`deadline_at`、`verdict`），塞进 JSON 就没法索引、也没法加 CHECK。

**`submissions` 的历史保留**（L2「旧提交保留但不参战」）：新提交是一条新行，旧行改 `is_active=0`。删除用不到，因为历史有价值——出问题时能查「他当时交的是什么」。

**`code_hash` / `size_bytes` 是 `code` 的函数，存下来是因为现算太贵（L67）。** 两个值只在插入时写一次：`code` 从不被 UPDATE（重新提交是插新行，只改 `is_active` / `frozen_at`），所以存的值不可能和源码不一致——这正是当初选择「现算不存」的理由，而实测把这个选择的代价算了出来：对局流每行要 join 两段源码，10 行 131 KB、47 ms 里 37 ms 花在读源码上，只为算一个 64 字节的 hash。

`size_bytes` 不能省成 `LENGTH(code)`：SQL 的 `LENGTH` 对 TEXT 数字符不数字节，一条含中文的提交会报出小于准入上限的体积。字节数必须由应用层（`store.size_bytes`）算。

历史行在启动时回填（`lifecycle._backfill_submission_digests`——SQL 算不了 sha256），跑完一次后是空操作（`submissions_missing_digest` 是只覆盖 `code_hash IS NULL` 的部分索引）。`tools/verify_digests.py` 可以随时重算比对，`--fix` 就地修复；这也是增量维护的数据的通用答案——**存下来的东西要有办法证明它还对**。

**`ratings` 的粒度是「人 × 题 × 赛道」**：L37 定的池子和 L14 定的快照，在 L48 之后都按赛道各算各的。

**`ratings` 行在提交时创建，不是在对局时。** 这是必须的，否则会死锁：

候选池的查询是 `JOIN ratings`——没有 `ratings` 行的人不在池子里。如果 `ratings` 行只在第一局结算时创建，那么：

1. 新人提交代码 → 没有 `ratings` 行
2. 他不在任何人的候选池里 → 没人能抽到他
3. 他永远打不了第一局 → `ratings` 行永远不会被创建

所以 `PUT /api/problem/{id}/tracks/{track}/submission` 成功时，同一个事务里：

```sql
INSERT INTO ratings (user_id, problem_id, value, updated_at)
VALUES (:user_id, :problem_id, 1500, :now)
ON CONFLICT (user_id, problem_id) DO NOTHING;
```

`ON CONFLICT DO NOTHING` 让重复提交不重置已有的分——只有第一次提交创建它。

**被解冻的人也在池子里。** 冻结是 `submissions.frozen_at`，不是 `ratings` 的状态；重新提交产生新行，评分不变。

**`ratings` 没有 `games_played`。** 它可以从 `versus_records` 数出来（快照表则是唯一例外，见下）：

```sql
SELECT COUNT(*) FROM versus_records v
 JOIN records r ON r.id = v.record_id
 WHERE (v.player_a = ? OR v.player_b = ?)
   AND r.state = 'finished'
   AND v.verdict NOT IN ('a_violation','b_violation');
```

### 2.3 对局：基础表 + 子表

一局的数据分两层，形状不同，所以放在两张表里：

| 层 | 谁需要它 | 各题型是否相同 |
|---|---|---|
| **派发层** | 平台和判题机 | **相同**——不论什么题型，都要派发、要 key、要超时回收 |
| **对局层** | 平台的对局逻辑 | **不同**——对战题有两个参与方和 rating，单次运行题只有一个提交和一个分数 |

```sql
-- 匹配申请：对战题专有（单次运行题没有「和谁打」这件事）
CREATE TABLE matches (
  id           INTEGER PRIMARY KEY,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  problem_id   TEXT    NOT NULL REFERENCES problems(id),
  track        TEXT    NOT NULL DEFAULT 'main',   -- L48
  status       TEXT    NOT NULL,             -- 见下
  queued_at    TEXT    NOT NULL,             -- FIFO 的唯一依据
  started_at   TEXT,
  finished_at  TEXT,
  games_target INTEGER NOT NULL DEFAULT 10,  -- L5
  end_reason   TEXT,                         -- 'violation' 等，给人看
  CHECK (status IN ('queued','running','finished','aborted','cancelled'))
);

-- 派发层：所有题型共用
CREATE TABLE records (
  id             INTEGER PRIMARY KEY,
  problem_id     TEXT    NOT NULL REFERENCES problems(id),
  seed           TEXT    NOT NULL,           -- 这一局的随机种子，建局时生成

  -- 这一局要用的选手代码，内容直接存在这里
  files          TEXT    NOT NULL,           -- JSON: {文件名: 代码内容}

  -- 这一局的并发玩家上限，建局时由题型填入（versus 填 2）
  players        INTEGER NOT NULL,

  -- 机器状态（派发、重派、过期）
  state          TEXT    NOT NULL,           -- created / dispatched / finished
  key            TEXT,                       -- 当前这次派发的 key
  sandbox_token_hash TEXT,                    -- 最后派给哪台的 token 的 SHA-256
  dispatched_at  TEXT,
  deadline_at    TEXT,                       -- key 期限 = 派发时刻 + 下放 120s + 沙箱硬钟（evaluationMs + 5%）+ 上传 60s
  dispatches     INTEGER NOT NULL DEFAULT 0, -- 发出过几次

  created_at     TEXT    NOT NULL,
  finished_at    TEXT,

  CHECK (state IN ('created','dispatched','finished'))
);

-- 对局层：对战题专有
CREATE TABLE versus_records (
  record_id      INTEGER PRIMARY KEY REFERENCES records(id),
  match_id       INTEGER NOT NULL REFERENCES matches(id),
  game_index     INTEGER NOT NULL,           -- 建行时 = 已建的局数 + 1（含作废局）
  player_a       INTEGER NOT NULL REFERENCES users(id),  -- a / b 是两个参与方的标签
  player_b       INTEGER NOT NULL REFERENCES users(id),

  -- 评测数据：Judge 的完整回答，原样保存
  outcome        TEXT,                       -- 合法 JSON，≤ 1 MB

  -- 平台唯一的判决字段，从 outcome 推导
  verdict        TEXT GENERATED ALWAYS AS
                   (json_extract(outcome, '$.result')) VIRTUAL,

  -- 那一刻的 rating：时间的函数，事后算不出来，必须当场记
  rating_a_before INTEGER,
  rating_a_after  INTEGER,
  rating_b_before INTEGER,
  rating_b_after  INTEGER,

  CHECK (outcome IS NULL OR json_valid(outcome)),
  CHECK (verdict IS NULL OR verdict IN
         ('a_win','b_win','draw','a_violation','b_violation'))
);
```

**为什么一局是「一行 `records` + 一行 `versus_records`」而不是一张表**：

- 派发、长轮询、超时回收的代码只认 `records`，**对所有题型都一样**。加一种新题型时这套代码一行不改。
- `versus_records` 的字段只在对战题里有意义。以后加单次运行题，它有自己的 `scored_records`（`submission_id`、`score`、`cases_passed`……），不会被迫继承一堆 `player_b = NULL`。
- `records.problem_id` 加 `problems.kind` 就能知道「这一行该有哪张子表」，不需要猜。

**`verdict` 必须在子表里**，因为它是生成列；SQLite 的生成列只能引用同一行的列，而它依赖 `outcome`。

**`outcome` 也必须在子表里**，同上——它是 `verdict` 的原料。

**`state <> 'finished' OR verdict IS NOT NULL` 这条 CHECK 不能跨表写**。SQLite 的 CHECK 只看本行。所以这条不变量（I4）改成应用层保证 + 测试断言。

#### `seed` 是什么，为什么不是 `a_is_black`

**`seed` 是平台给这一局的随机种子。** 建局时生成（`secrets.token_hex(16)`），随派发通过 `heurena.json` 下发给 Judge。重派时发同一个种子——所以同一局跑几遍，游戏内的随机决定都一样。

它在 `records` 而不是 `versus_records` 里，因为**所有题型都需要随机性**：单次运行题要随机 seed 生成测试输入，对战题要随机决定谁先手。

**颜色、先手、开局布局这类东西不在平台里。** 平台知道的是「有两个参与方 a 和 b，各有一份代码」——这是对战题的定义（N5 / X1b），平台必须有这个概念才能分配代码和更新分数。**它不知道 a 是不是黑棋**，那是五子棋的规则。

Judge 读到种子之后自己决定：`random.Random(seed).random() < 0.5` 决定谁先手，或者做任何它想做的随机化。

**这样做换来什么**：

| 平台知道 | 平台不知道 |
|---|---|
| 有两个参与方 | 谁是黑棋 |
| 谁用哪份代码 | 先手优势有多大 |
| 哪一方赢了（`a_win` / `b_win`） | 怎么赢的 |
| 每一局拿到了什么种子 | 种子怎么用 |

**代价**：平台不再能验证「颜色是不是 50/50」。那成了 Judge 的责任。Judge 是受信代码（S3），而且是你自己写的。

#### 对战题的预设，哪些是合理的

平台对「对战题」的预设只有这些，它们都是平台自己的概念：

| 预设 | 为什么合理 |
|---|---|
| 一局恰好两个参与方 | 对战题的定义（N5 / X1b） |
| 双方各有一份代码 | L33 |
| 一次 match 打 10 局 | L5，平台的对局编排 |
| `maxPlayers = 2` | 派发信封里声明同时存活的 Player 上限（S58） |

**不支持的是「一局 N 个参与方」**——那需要改表结构（`player_a` / `player_b` 两个外键）。v1 只有对战题，可以接受；真要支持四人题，那是另一套题目类型，不是改几个字段的事。
```

#### `matches.status` 的五个值

| 值 | 含义 | 能取消吗 |
|---|---|---|
| `queued` | 在 FIFO 队列里等 | **能** |
| `running` | 正在打这 10 局 | 不能（L18 改写为「评测中不允许取消」） |
| `finished` | 打满了 10 局有效局 | — |
| `aborted` | 因为违规被中止（L25） | — |
| `cancelled` | 用户自己在排队时取消了 | — |

#### `versus_records` 里的两层数据

这张表同时装着两种归属不同的数据，但**没有再拆**：

| 层 | 字段 | 平台怎么对待 |
|---|---|---|
| **对战题共用** | `match_id` … `rating_b_after` | 对战逻辑只读这些 |
| **每题自己的** | `outcome` 一整列 | 原样存，**从不解析字段名** |

两层唯一的交集是 `verdict`：它从 `outcome.result` 自动算出，是有类型、可索引、可加约束的一列。这就是 L38 说的「outcome 必须含 `result`，五种值之一」。

**Server 不许做的事**（S2 黑箱的直接推论）：

| 不做 | 为什么 |
|---|---|
| 解析 `outcome` 的 `reason` / `moves` / `score` | 题目语义，Server 不懂 |
| 为某道题加专属列 | 换一道题就要改表 |
| 按 `outcome` 内容查询 | 那属于题包自己的工具 |
| 校验 `result` 以外的任何字段 | 只认 L38 那一个 |

#### 为什么 `verdict` 是生成列

它不独立存在，是 `outcome` 的投影。想改它必须先改 `outcome`——物理上杜绝了「两处说法不一致」。

实测（SQLite 3.45.1）：生成列可以建索引（`SEARCH versus_records USING INDEX ...`）、可以进 `CHECK`、非法值会被拒绝。

有一个后果要记住：**如果 Judge 发来合法 JSON 但没有 `result` 字段，它会通过数据库的 CHECK（因为 verdict 是 NULL，而 CHECK 允许 NULL）但过不了应用层的检查。** 所以 Server 必须在写库之前自己验证 `result` 的存在和取值——数据库的 CHECK 是最后一道闸，不是第一道。（本来就要检查，否则没法报 `bad_outcome`。）

**「状态是 finished 的一定有 verdict」这条不变量跨了两张表**，SQLite 的 CHECK 只看本行，所以它由应用层保证，测试断言（§六 I4）。

#### `dispatches` 和 `sandbox_token_hash` 为什么保留

这两个是本模型里唯一无法从别处推导的「计数/状态」：

- `dispatches`：没有派发历史表，它是「发出去过几次」的唯一记录。
- `sandbox_token_hash`：最后一次派给哪台机器，只有当场写才知道。存的是 token 的 SHA-256（与 `sandboxes.token_hash` 同口径），库泄露不泄明文凭据。

要删掉它们就需要再开一张「派发历史表」，那就是为诊断信息拆表，不值得。

#### 为什么 `outcome` 和 `versus_records` 在一起，而不是再拆一张子表

`outcome` 是 Judge 对「这一次评测」的回答。对对战题来说，它的形状由五子棋定；但**它和对局字段是同一层的**（都只在有对局的题型里存在）。

再拆一张子表（`outcome` 一张、对战字段一张）不会带来任何好处：两张子表永远是一对一的关系，join 两次比 join 一次慢，而且没有一个查询需要单独访问 `outcome`。

如果将来出现「一局 1 MB 判决书」这类题目，再考虑拆——那时有实测的读放大数据，而不是现在的猜测。

### 2.4 运维

```sql
CREATE TABLE sandboxes (
  token_hash   TEXT PRIMARY KEY,             -- SHA-256(token)
  label        TEXT NOT NULL,                -- 给人看：这是哪台机器
  created_at   TEXT NOT NULL,
  last_poll_at TEXT
);

CREATE TABLE refusals (
  sandbox_token_hash TEXT    NOT NULL,
  record_id     INTEGER NOT NULL REFERENCES records(id),
  refused_at    TEXT    NOT NULL,
  detail        TEXT,                        -- 判题机给的原因
  PRIMARY KEY (sandbox_token_hash, record_id, refused_at)
);

CREATE TABLE rating_snapshots (
  problem_id     TEXT    NOT NULL REFERENCES problems(id),
  user_id        INTEGER NOT NULL REFERENCES users(id),
  track          TEXT    NOT NULL DEFAULT 'main',  -- L48
  rating         INTEGER NOT NULL,
  rank           INTEGER NOT NULL,
  wins           INTEGER NOT NULL DEFAULT 0,       -- 冻结那一刻的战绩，不重算
  losses         INTEGER NOT NULL DEFAULT 0,
  draws          INTEGER NOT NULL DEFAULT 0,
  forfeits       INTEGER NOT NULL DEFAULT 0,
  matches_played INTEGER NOT NULL DEFAULT 0,
  last_game_at   TEXT,
  last_submit_at TEXT,                             -- L58：冻结时的出战代码提交时间
  frozen_at      TEXT    NOT NULL,
  PRIMARY KEY (problem_id, user_id, track)
);
```

**为什么只有这一张表存了算得出来的数。** `matches.games_completed` 和 `ratings.games_played` 都被删掉了（见 §七），因为可以从 `versus_records` 数出来。快照是例外：它要的是**那一刻**的数，而 L14 允许结束后继续打——重算出来的数和当时看到的不一样。快照的职责就是不变，所以它必须自带这份数据。

**`games_played` 不存，因为它是 `wins + losses + draws`。** 总数和分量并列存，就是同一件事存两份——任何一边写错都会漂移，而漂移在最终榜上最难发现。接口层相加得出 `gamesPlayed`。

**`forfeits` 单独一列，不从 `wins/losses` 推。** 作废局（L24）对双方都不算胜不算负，所以「我输了几局」和「我被判罚了几局」是两个问题。

**`refusals` 是 Server 侧唯一必须的冷却机制。** 收到 `insufficient_memory` 后，一段时间内不再把这个评测派给这台机器（对接报告 §2.6）。Sandbox 分不清「这个任务」和「另一个同样大的任务」，所以它没法自己解决。

**`rating_snapshots` 的存在就是「这条赛道已结束」的标志**（L14，L48）。结束时间到了，后台任务把当时每条赛道的 `ratings` 各复制一份进来；之后 `ratings` 继续更新，快照不动。一条赛道可以有快照而另一条没有——它们各自独立冻结。

---

## 三、索引

```sql
-- 一个人在一条赛道上同时只能有一个排队中或评测中的申请（L48）
CREATE UNIQUE INDEX matches_one_active_per_user
  ON matches(user_id, track) WHERE status IN ('queued','running');

-- FIFO 队列的取出顺序
CREATE INDEX matches_queue ON matches(status, queued_at, id);

-- 闸门和候选池都问「这个 (题, 赛道) 上在跑几局」
CREATE INDEX matches_by_track ON matches(problem_id, track, status);

-- 一人一题一赛道只有一条激活的提交（L2，L48）
CREATE UNIQUE INDEX submissions_one_active
  ON submissions(user_id, problem_id, track) WHERE is_active = 1;

-- 待派发的评测
CREATE INDEX records_dispatchable
  ON records(state, id) WHERE state = 'created';

-- 过期扫描
CREATE INDEX records_deadline
  ON records(state, deadline_at) WHERE state = 'dispatched';

-- 同一个 key 在库里最多出现一次
CREATE UNIQUE INDEX records_key ON records(key) WHERE key IS NOT NULL;

-- 一个 match 的局按顺序查（先经 versus_records 找 record_id）
CREATE INDEX versus_records_by_match ON versus_records(match_id, record_id);

-- 按结果统计
CREATE INDEX versus_records_verdict ON versus_records(verdict);

-- 登录态清理
CREATE INDEX sessions_by_user ON sessions(user_id);
CREATE INDEX sessions_expiry  ON sessions(expires_at);

-- 拒收冷却查询
-- No extra index: the primary key is already (sandbox_token_hash, record_id,
-- refused_at), which is exactly the lookup order.

-- 工程题：这台提交的提交，按时间倒序（榜与「最新一份」都问这个）
CREATE INDEX engineering_submissions_by_user
  ON engineering_submissions(user_id, problem_id, track, id DESC);
-- 系统测试开始：走每人在本题每赛道最新的那份
CREATE INDEX engineering_submissions_by_problem
  ON engineering_submissions(problem_id, track, id DESC);
-- 算一个提交还有多少 record 在飞
CREATE INDEX engineering_jobs_in_flight
  ON engineering_jobs(submission_id, phase);
```

### 约束各自代替了哪段代码

| 约束 | 保证的事 |
|---|---|
| `matches_one_active_per_user` | 「一个人在同一条赛道上同时只能有一个自己的申请」。数据库直接拒绝，不靠应用检查 |
| `submissions_one_active` | 「一人在一条赛道上只有一份出战代码」（L2，L48） |
| `records_key` | 派发时换新 key；重复就是 bug，立即暴露 |
| `versus_records.record_id` 主键 | 一局最多一条对战记录 |
| `engineering_jobs.record_id` UNIQUE | 一条 record 只服务一个提交的一例 |
| `records` / `versus_records` 的 CHECK 们 | `state` 只有三个值；`outcome` 必须合法 JSON；`verdict` 只有五个值 |
| `engineering_*` 的 CHECK 们 | `phase` 只有 `contest` / `system`；`status` / `st_status` 是封闭集合 |

**跨表的不变量由应用层保证**（§六 I4）：`records.state='finished'` 时 `versus_records.verdict` 必须非空。SQLite 的 CHECK 不能跨表。

---

## 四、一局的生命周期

### 4.1 两个状态机

**`matches.status`**

```
                用户点匹配
                    │
                    ▼
              ┌──────────┐   轮到它（闸门放行）   ┌──────────┐
              │  queued  │ ───────────────────► │ running  │
              └────┬─────┘                       └────┬─────┘
                   │ 用户取消                          │
                   ▼                                  │ 满 10 局
              ┌───────────┐                           ▼
              │ cancelled │                      ┌──────────┐
              └───────────┘                      │ finished │
                                                 └──────────┘
                                                    ▲
   aborted（违规中止，L25）─────────────────────────┘
```

| 状态 | 什么意思 | 谁会让它变化 |
|---|---|---|
| `queued` | 在 FIFO 队列里等 | 用户取消 → `cancelled`；轮到它 → `running` |
| `running` | 正在打这 10 局 | 打完 10 局 → `finished`；自己违规 → `aborted` |
| `finished` | 打满了 10 局有效局 | 终态 |
| `aborted` | 因为违规被中止（L25） | 终态 |
| `cancelled` | 用户排队时自己取消 | 终态 |

**`records.state`**

```
created ──派发──► dispatched ──结果有效──► finished
   ▲                   │
   │                   ├──拒收（insufficient_memory）──► created
   └───────────────────┤
                       └──超时（deadline_at 过了）──► created
```

只有三个值。失败重派不是另一个状态，就是**回到 `created`**。

**没有 `cancelled` 状态，因为不会发生**：

| 场景 | 有在途 record 吗 | 为什么 |
|---|---|---|
| 用户取消 match | **没有** | 只有 `queued` 的 match 能取消（已定）。而 `queued` 的 match 还没有任何 record——调度器只给 `running` 的 match 建局 |
| 违规中止 match | **没有** | 中止发生在某一局的结果处理里，那一局此时已是 `finished`。而调度器只在「这个 match 一局在途的都没有」时才建下一局，所以任何时刻最多一条在途 |

**重派不会产生多行 record**：重派复用同一行，只是换 `key`、`dispatches` 加一。所以「同一局有两个在途副本」这件事不存在。

**唯一的例外是手动改数据库**（L20 / L31 允许）。如果你把一个卡住的 `running` match 直接改成中止，而它正好有一局在途，那一局的结果回来时会走到 §4.5 第 2 步——它发现 match 已不在 `running`，**正确地不更新 rating**，只把结果存下来。所以那一步保留，作为对手动操作的防御。

### 4.2 建局（对战题）

轮到某个 match 打下一局时，写两张表：

```
1. 数这个 match 已建的局数 → 新局的 game_index = 那个数 + 1
   注意是「已建的」，不是「有效局」——作废局也占一个序号
2. 从候选池抽对手（L9/L10）
3. 生成这一局的随机种子
4. 确定谁是 player_a（发起者 / 被抽中者），固定双方此刻的激活提交 id
5. INSERT records（派发层）+ INSERT versus_records（对局层），同一事务
```

**`game_index` 数已建的局而不是有效局**：如果数有效局，作废局之后建的新局会和作废那局撞序号（都是 4），破坏不变量 I6。

**`player_a` 填谁**：这一局属于谁的 match，谁就是 `player_a`。`player_b` 是被抽中的对手。

这个选择和「谁先手」无关——先手由 Judge 按 `seed` 决定（见 §2.3）。`a` / `b` 只是两个参与方的标签，用来标记「谁发起这一局」。

```sql
BEGIN IMMEDIATE;

INSERT INTO records (problem_id, seed, files, players, state, created_at)
VALUES (
  :problem_id, :seed,
  json_object('player_a.py', :code_a, 'player_b.py', :code_b),
  :players,
  'created', :now
);

-- 用 last_insert_rowid() 拿到刚生成的 id
INSERT INTO versus_records (
  record_id, match_id, game_index, player_a, player_b
) VALUES (
  last_insert_rowid(), :match_id, :game_index, :me, :opponent
);

COMMIT;
```

**两个 INSERT 必须同一事务**：不能出现「`records` 有一行但 `versus_records` 没有」——那是一个派发得出去、但结算不了的局。

**代码内容是建 record 时读出来、写进 `records.files` 的。** 之后这一局跑几遍都用这份——同一个人在两遍之间改了代码，不影响已经在途的这一局。

**种子**：`secrets.token_hex(16)`，32 个十六进制字符。它随派发通过 `heurena.json` 下发给 Judge（见 §4.3），Judge 用它决定这一局里所有随机的事——五子棋就是谁先手。

**为什么平台不掷硬币决定谁先手**：颜色是五子棋的规则，不是对战题的定义。见 §2.3「`seed` 是什么」。

**为什么这一步就把提交 id 固定下来**：重派时按 id 读代码，同一局跑三遍用的还是同一份代码。如果每次派发都取「当前激活的提交」，同一个人在两遍之间改了代码，这一局的结果就说不清是在测哪份代码了。

**这一步不改 `matches`。** 局数是从 `versus_records` 数出来的，不需要计数器。

### 4.3 派发

判题机来要任务时，用一条语句完成「挑一个」和「占住它」：

```sql
UPDATE records
   SET state        = 'dispatched',
       key          = :new_key,
       dispatched_at = :now,
       deadline_at   = :now + 120s + 硬钟(evaluationMs + 5%, 下限 2s) + 60s,
       sandbox_token_hash = :token_hash,
       dispatches    = dispatches + 1
 WHERE id = (
   SELECT r.id FROM records r
    WHERE r.state = 'created'
      AND NOT EXISTS (
        SELECT 1 FROM refusals f
         WHERE f.record_id = r.id
           AND f.sandbox_token_hash = :token_hash
           AND f.refused_at > :cool_down_start)
    ORDER BY r.created_at, r.id
    LIMIT 1)
RETURNING *;
```

要点：

| 部分 | 作用 |
|---|---|
| `state='created'` | 只看还没派发的 |
| `NOT EXISTS (refusals ...)` | 这台机器刚拒收过的，不再派给它（对接报告 §2.6） |
| `ORDER BY created_at, id` | 先来先派；加 `id` 是因为时间戳可能撞 |
| 一条语句 | 两个并发的取任务请求只有一个能改到那行 |
| `RETURNING *` | 拿到 `key` 和整行的字段来构建派发包 |

**`deadline_at` 是这次派发的 key 期限**：派发时刻 + 下放 120 秒 + 沙箱硬钟（`evaluationMs` 外加 5% 余量，下限 2 秒）+ 上传 60 秒。下放与上传是平台常量（`dispatch/api.py` 的 `DELIVERY_WALL_MS` / `UPLOAD_WALL_MS`）；`evaluationMs` 是题包 `limits` 里的必填字段，两题型共用、没有默认值。有模型的派发在 `/ready` 时把 `dispatched_at` 与 `deadline_at` 重锚到就绪时刻。

**`deadline_at` 过期后 `reclaim_expired` 把记录改回 `created`、清掉 key**（见 §4.8）。这是「判断机器没回话」的路径，不算评测失败、不产生 verdict：结果迟到会拿到 409，记录被重派。

**改到 0 行时**：说明此刻没有可派的，挂住等下一轮或者返回 204。

#### 派发包里放什么

`RETURNING *` 拿到行之后，Server 组装 `/work` 的响应（格式见 `heurena-sandbox/docs/协议设计.md` §3.1）：

```jsonc
{
  "evaluationId": "42",              // records.id 的字符串
  "key": "<新 key>",
  "judge": {
    "entry": "<meta.json 的 judge 字段>",
    "files": {
      "judge.py": "<题目目录的 judge 文件>",
      "<resources 声明的文件>": "...",
      "heurena.json": "{\"seed\": \"...\", \"budget\": {\"judgeWallMs\": 160000}}"
    }
  },
  "players": {
    "a": {"source": "...", "language": "python", "modelRef": null, "resources": [...]},
    "b": {"source": "...", "language": "cpp", "modelRef": null, "resources": [...]}
  },
  "models": [],                       // [{hash, bytes}]，无模型为空数组
  "limits": {"cpuMs": 10000, "wallMs": 60000, "playerMemMb": 512, "procLimit": 8, "evaluationMs": 160000},
  "judgeMemMb": 64,
  "evaluationWallMs": 168000,         // limits.evaluationMs + 5% 外加收尾余量
  "judgeWallMs": 160000,              // 题包 limits.evaluationMs 原值
  "maxPlayers": "<records.players 的值>"
}
```

**`judge.files` 只含题包入口、它的 `resources` 和平台写的 `heurena.json`**，不含选手代码；选手代码只经 `players.<side>.source` 进入（Z1）。`resources` 同时挂在每个 player 上，沙箱据此复制给玩家目录。

**`/work` 不读 `submissions` 表。** 选手代码通过题型注入的 resolver 从 `records.files`（提交 id 引用）解析成 `players`。

**`heurena.json` 是平台给 Judge 的一封信。** 里面只有平台自己的数据，不含游戏规则：

```json
{ "seed": "9f3c8a1b2d4e5f60718293a4b5c6d7e8",
  "budget": { "judgeWallMs": 160000 } }
```

- `seed`：建局时生成（工程题取题包固定种子），存在 `records.seed`；**重派时发同一个**——同一局跑几遍，游戏内的随机决定不变
- `budget.judgeWallMs`：判题程序自己的期限 = 题包声明的 `evaluationMs` 原值，judge 读它自设 deadline；沙箱硬钟在 `evaluationMs` 之外另加收尾余量（`max(2000, ceil(evaluationMs × 0.05))`），judge 在余量内完成归责并调用 `finish`
- Judge 读它、用 `random.Random(seed)` 决定谁先手（或任何它想随机化的事）
- 题目目录里不允许有同名文件（保留文件名，和 `player_a.py` / `player_b.py` 一样）

**`Date` 响应头用 `dispatched_at` 的值，不是「现在」。** 两者差几个微秒，但语义不同——Sandbox 用这个头校准评测墙钟的起点（S80）。用错会让每次 `wall_killed` 都晚到。有模型的派发在 `/ready` 应答里用 `startedAt` 给出重锚时刻。

### 4.4 结果处理：完整分支

这是整个 Server 最容易出错的地方。判题机 POST 一个结果，带着它那次派发的 `key`。

**`ok:false` 先按 `error.kind` 分流**：`insufficient_memory` 走拒收回池（§4.7）；其余 kind 是评测失败——record 照常置 `finished`，问题类型按自己的规则记录（工程题 case 记 `evaluation_failed`，versus 保持 `outcome` 为 NULL 的无判决），不重派、不算选手 0 分。

**第一步：原子地尝试落库**

```sql
BEGIN IMMEDIATE;

UPDATE records
   SET state = 'finished', finished_at = :now
 WHERE key = :key AND state = 'dispatched';

-- 影响 1 行才继续；0 行就 ROLLBACK，走下面的分支
UPDATE versus_records SET outcome = :outcome
 WHERE record_id = :record_id;

COMMIT;
```

**第二步：按影响行数决定走哪条路**

| 影响行数 | 再查什么 | 情况 | 回什么 | 做什么 |
|---|---|---|---|---|
| **1** | — | 有效结果 | 200 | 往下走「结算」 |
| 0 | `SELECT state FROM records WHERE key=:key` | 查到，`state='finished'` | **200** | **什么都不做**。这是重复送达 |
| 0 | 同上 | 查到，`state='created'` | 409 | 这局已被回收重派，结果作废 |
| 0 | 同上 | 查不到 | 409 | 不认识的 key |

**为什么重复要回 200 而不是 409。** Sandbox 在没收到 200 时按 1/2/4/8/16 秒退避重发（协议 §3.2）。它重发说明它上次没收到我们的确认——但**我们其实已经处理过了**。回 409 会让它的日志记「结果被拒」，排查时误导人。回 200 让它停止重试，且语义正确：结果确实收到了。

**409 只在真的作废时用**：结果来自一次已经不存在的派发。

**`WHERE key=? AND state='dispatched'` 是这条路径的全部安全性**：两个相同的请求同时到达时，只有一个能改到那一行。另一个改到 0 行，走「重复送达」分支。

### 4.5 有效结果做什么（一个事务）

**上一步的 `UPDATE` 和结算必须在同一个事务里**——否则会出现「状态已改成 finished，但 rating 没更新」。所以正确的顺序是：

```
BEGIN IMMEDIATE;

  -- 1. 落结果
  UPDATE records SET state='finished', finished_at=:now
   WHERE key=:key AND state='dispatched';
  --    改到 0 行 → ROLLBACK，走 §4.4 的分支表

  UPDATE versus_records SET outcome=:outcome WHERE record_id=:record_id;

  -- 2. 检查这个 record 所属的 match 状态（同时取它的 problem_id 和 track）
  SELECT status, problem_id, track FROM matches WHERE id = :match_id;
  -- 如果是 aborted / cancelled：这一局不该更新 rating
  --   → COMMIT，回 200（结果留着供诊断，但不影响任何人的分数）
  -- 注意：只查这一局所属的那个 match，不是查双方的 match

  -- 3. 正常路径：算 Elo（纯函数，零和）
  --    K=32，初始 1500（L6）
  --    winner 得 K*(1-expected)，loser 得 -(同样多)

  -- 4. 写回双方 rating（按赛道，L48）
  UPDATE ratings SET value = :a_new, updated_at = :now
   WHERE user_id = :a AND problem_id = :problem AND track = :track;
  UPDATE ratings SET value = :b_new, updated_at = :now
   WHERE user_id = :b AND problem_id = :problem AND track = :track;

  -- 5. 把「当时的分」写进 versus_records（不可推导，必须当场记）
  UPDATE versus_records SET
    rating_a_before = :a_old, rating_a_after = :a_new,
    rating_b_before = :b_old, rating_b_after = :b_new
   WHERE record_id = :record_id;

  -- 6. 推进这个 match
  --    COUNT 有效局（state='finished' 且 verdict 不是 violation）
  --    满 games_target → status='finished', finished_at=:now

COMMIT;
```

**第 6 步数的是有效局，不是已建的局。** 这和 §4.2 的 `game_index` 用的是两个不同的计数：

| 用途 | 数什么 | 为什么 |
|---|---|---|
| `game_index`（建局时） | **已建的局数** | 保证序号不重复（作废局也占了序号） |
| match 是否打完（结算时） | **有效局数** | L26 说「直到打满 10 局**有效**对局」——作废局不计数 |

这两个数在正常路径下一样（没有作废局），只有违规作废时才会分叉。搞混的话：

- 用「已建」判结束 → 对手在 10 局里遇到 2 次违规作废，只打了 8 局有效就结束了（违反 L26）
- 用「有效」做 `game_index` → 作废局之后会撞序号（违反 I6）

**第 2 步不可省。** 一个 match 可以在 `running` 的同时被中止（自己违规）或被取消——而它可能有一个已经派发出去的 record。那个结果到达时，第 1 步的 UPDATE 会成功（改到 1 行），但**绝不能更新 rating**：这个 match 已经不以成绩结算了。

**第 1 步和结算同一事务的理由**：如果分成两个事务，中间崩溃会让这一局停在「已结束但没有 rating 变化」——一个不可恢复的状态（没有任何东西会再来处理它，因为 key 已经消费掉了）。

### 4.6 违规结果

`verdict` 是 `a_violation` 或 `b_violation` 时，事务里的第 3–6 步换成：

```
  -- 3'. 不更新 ratings（作废局，L24）
  --     也不写 rating_* 快照（留 NULL）

  -- 4'. 冻结违规方的激活提交（L22，只影响这道题）
  UPDATE submissions SET frozen_at = :now
   WHERE user_id = :violator AND problem_id = :problem
     AND track = :track AND is_active = 1;       -- 只冻这条赛道（L48）

  -- 5'. 中止违规方自己的 match（L25）
  --     注意：不是「这一局所属的 match」，是「违规方的 match」
  UPDATE matches SET status='aborted', finished_at=:now, end_reason='violation'
   WHERE user_id = :violator AND problem_id = :problem AND track = :track
     AND status IN ('queued','running');
```

#### 第 5' 步的 `WHERE` 为什么不是 `id = :match_id`

这是最容易写错的一处。`versus_records.match_id` 是**发起这一局的那个 match**，它属于 `player_a` 或 `player_b` 中的某一个——**不一定是违规方**。

对照 L25 / L26：

| 谁发起这一局 | 谁违规 | 该中止哪个 match |
|---|---|---|
| A（`match_id` 是 A 的） | **A** | **A 的**——就是这一局的 match |
| A（`match_id` 是 A 的） | **B** | **B 的**——B 自己的 match（可能不存在，也可能在打另一道题） |
| B 发起（A 被抽中） | **A** | **A 的**——A 自己可能有一个 match |
| B 发起 | **B** | **B 的**——就是这一局的 match |

**所以不能按这一局的 `match_id` 中止，必须按违规方的 `user_id` 查。** 用 `:match_id` 的话，「A 发起、B 违规」这种情况会错误地中止 A 的 match，而 B 的 match（如果有）会继续跑——两边都错。

`status IN ('queued','running')` 也算上 `queued`：违规方可能正在另一道题上排队。按 L25「剩余局不打」，排队中的也该撤掉。

**如果违规方没有 match**（他只是被别人抽中，自己没在打），这条 UPDATE 改到 0 行——那是正常的，不是错误。

#### 对手的 match 不动

L26：对手继续，这一局不算数，继续抽，直到打满 10 局**有效**对局。

**唯一可能被波及的情况**：如果违规方恰好**就是**这一局的发起者，那么这一局的 match 就是他的，中止它等于中止了这一局所属的 match。这时对手的 match（他自己的，如果正在打）**仍然不动**——两个 match 是独立的。

**没有「回收在途 records」这一步，因为不会有在途的**：中止发生在这一局的结果处理里，它已经是 `finished`；而调度器只在「这个 match 没有在途局」时才建下一局，所以任何时刻最多一条在途。重派复用同一行 record，不产生第二个副本。

（如果将来真的出现了——比如你手动改数据库把某个 match 中止了，而它有一局在途——那一局的结果回来时会在 §4.5 第 2 步被拦下，不更新 rating。所以不需要额外清理。）

**记录上留什么**：`verdict='a_violation'` 或 `'b_violation'`，`rating_*` 全为 NULL。界面显示「代码不符合题目规范」并指明是哪一方（已定）。

**冻结只影响那一道题的那一条赛道**（已定，L48）。其他题、以及同一道题的另一条赛道，提交和 rating 都不受影响。

### 4.7 拒收

```sql
INSERT INTO refusals (sandbox_token_hash, record_id, refused_at, detail)
VALUES (:token_hash, :record_id, :now, :detail);

UPDATE records
   SET state = 'created', key = NULL
 WHERE id = :record_id AND key = :key;
```

**`dispatches` 不动。** 拒收是「没接」，不是「跑了」——它没有消耗判题机的任何资源。

**冷却窗口**目前是 5 秒（配置值）。实际行为由派发语句里的 `NOT EXISTS` 实现。

### 4.8 超时回收

每秒扫一次：

```sql
SELECT id FROM records
 WHERE state = 'dispatched' AND deadline_at < :now;
```

对每一行：

```sql
UPDATE records
   SET state = 'created', key = NULL
 WHERE id = :record_id AND state = 'dispatched';
```

**`WHERE state='dispatched'` 不能省。** 扫描和更新之间，结果可能刚好到达。带上这个条件，谁先到谁生效：结果先到就把状态改成 `finished`，回收语句改到 0 行，这一局正常结算；回收先到就把状态改回 `created`，结果到达时 `UPDATE ... WHERE key=? AND state='dispatched'` 改到 0 行 → 409。

**旧 key 的字段不清理。** 它被置为 NULL 之后，旧结果回来时 `WHERE key=?` 就匹配不到了。

### 4.9 事务边界一览

| 操作 | 几条语句 | 是否一个事务 |
|---|---|---|
| 建局 | INSERT records + INSERT versus_records | **是** |
| 派发 | 1 条 UPDATE | 单语句，天然原子 |
| 正常结果 | UPDATE records + UPDATE versus_records(outcome) + 2×UPDATE ratings + UPDATE versus_records(rating_*) + UPDATE matches | **是** |
| 违规结果 | UPDATE records + UPDATE versus_records(outcome) + UPDATE submissions + UPDATE matches | **是** |
| 评测失败（`ok:false` 非拒收，或 outcome 带 `evaluationFailed`） | UPDATE records(finished) + 问题类型按规则记录：工程题 case 行 `evaluation_failed` / versus 留 `outcome` NULL | **是** |
| 拒收 | INSERT refusals + UPDATE records | **是** |
| 超时回收 | 1 条 UPDATE | 单语句 |
| 取消 match | 1 条 UPDATE matches | 单语句 |
| **提交代码** | **UPDATE submission(is_active=0) + INSERT submission + INSERT ratings** | **是** |
| 写快照 | 读 ratings + INSERT snapshots | **是** |
| 注册 | INSERT users + UPDATE invites | **是** |

**提交代码为什么是一个事务**：三个动作必须一起成功。如果旧提交已经下架、新提交还没插进去就崩了，这个人就失去了出战代码；如果没有创建 `ratings` 行，他永远不会进候选池（§2.2）。

**取消 match 是一条语句就够的。** 因为只有 `queued` 的 match 能取消，而 `queued` 的 match 还没有任何 record——没有任何东西要跟着改。

```sql
UPDATE matches SET status='cancelled', finished_at=:now
 WHERE id=:match_id AND status='queued';
```

`WHERE status='queued'` 不能省：它让「取消一个已经开打的 match」改到 0 行，接口据此回 409 `match_running`（而不是靠应用层先查一次再改，那有竞争）。

**建局为什么是两个 INSERT 却只算「一个事务」**：两条语句必须一起成功。如果只插了 `records` 而 `versus_records` 失败，会出现一条派发得出去、但结算不了的局——它能被派给判题机、跑完、结果回来却没有地方放。这是拆表的直接代价，写在 §六 I14。

---

## 五、查询示例

### 对局记录（L17、L52）

一条 SQL。**`/tracks/{track}/games`** 是一条赛道的对局流（中性行，L54）；`?by=<user_id>` 只加一个 `(v.player_a=:by OR v.player_b=:by)` 的过滤。题目页不再带对局数据（L53），所以只有这一种形状。

```sql
SELECT v.record_id, rec.finished_at, v.verdict, m.track,
       ua.username, ub.username,
       v.rating_a_before, v.rating_a_after,
       v.rating_b_before, v.rating_b_after
  FROM versus_records v
  JOIN records rec ON rec.id = v.record_id
  JOIN matches m ON m.id = v.match_id
  JOIN users ua ON ua.id = v.player_a
  JOIN users ub ON ub.id = v.player_b
 WHERE m.problem_id = :problem
   AND m.track = :track          -- L54：赛道是查询的一部分，不是可选过滤
   AND rec.state = 'finished'
   -- 带 by 时追加：AND (v.player_a = :by OR v.player_b = :by)
 ORDER BY v.record_id DESC
 LIMIT :limit OFFSET :offset;
```

**行是中性的**：双方都点名（`playerA` / `playerB`），`verdict` 原样返回，四个 rating 字段成对给出。前端要判断「谁赢了」就自己结合 `playerA` 和 `verdict`——不在服务端翻译，因为翻译方向取决于它想给谁看。

**一个坑：不能用 `matches.user_id` 过滤。** `matches.user_id` 是**发起这个 match 的人**，一局里的另一方只是被抽中的对手。一个从没排过队、但被反复抽中打满全场的人，在 `versus_records` 里每局都有他，在 `matches` 里却一行都没有。用 `user_id` 过滤会让他的记录消失——冻结快照已经踩过这个坑（见 §榜单）。

**查询里没有颜色。** 平台不知道这一局谁执黑——那是 Judge 用 `seed` 决定的事（§4.2）。

### 候选池（L37）

```sql
SELECT s.user_id, r.value, s.submitted_at
FROM submissions s
JOIN ratings r ON r.user_id = s.user_id
              AND r.problem_id = s.problem_id
              AND r.track = s.track          -- L48：这个赛道自己的分
WHERE s.problem_id = :problem
  AND s.track = :track
  AND s.is_active = 1
  AND s.frozen_at IS NULL
  AND s.user_id <> :me
ORDER BY s.submitted_at, s.user_id;
```

「在池子里」= **这条赛道上**有激活的提交且没被冻结。提交本身带 `track`，所以 AI 赛道的代码和人类赛道的代码是两个独立的池子成员。

**和这个人是否正在打自己的 match 无关**——取消匹配不撤回代码。

### 抽对手（L9/L10）

```sql
-- x ~ N(我的 rating, 200²)，选 |rating − x| 最近的
-- 实际实现：Python 里算，候选池最多 20 行
```

抽样在应用层做：候选池最多 20 人，线性扫描比 SQL 表达更清楚。

规则（L9 / L10）：

1. 从候选池里排除自己。
2. 抽 `x ~ N(我的 rating, 200²)`。
3. 选 `|rating − x|` 最近的。
4. 平局时选**上架时间最早**的（`submissions.submitted_at`）。

**候选池可能为空**——那时不建局，match 停在 `running` 等有人可用（已定：阻塞在评测中，按 L20 手动处理）。

### 我在这道题的提交状态（题目页用）

```sql
SELECT s.id, s.code, s.submitted_at, s.is_active, s.frozen_at
FROM submissions s
WHERE s.user_id = :me AND s.problem_id = :problem
  AND s.track = :track AND s.is_active = 1;
```

每条赛道一行（唯一索引 `(user_id, problem_id, track) WHERE is_active=1`，L48），所以 `track` 是查询的一部分，不是可选的过滤。

`frozen_at IS NOT NULL` 表示**这条赛道上**被冻结（L22）。**重新提交会产生新行，新行不带 `frozen_at`**，所以「重新提交才能恢复」是数据模型自带的，不需要额外逻辑。提交 AI 赛道不会解冻人类赛道那份。

### 我在这道题的匹配状态

```sql
SELECT id, track, status, queued_at, started_at
FROM matches
WHERE user_id = :me AND track = :track
  AND status IN ('queued','running');
```

唯一索引 `(user_id, track) WHERE status IN ('queued','running')` 保证每条赛道最多一行（L48）。**查的是赛道，不是题目**：同一个人在 AI 赛道的 match 和人类赛道的 match 互不影响，所以 `GET /problems/other/tracks/ai/match` 会返回同一个 match。

### 排队位次

```sql
SELECT COUNT(*) + 1
FROM matches
WHERE status = 'queued'
  AND (queued_at, id) < (:my_queued_at, :my_id);
```

「我前面还有几个人」= 比我早申请的排队中 match 数量。**跨题目、跨赛道**——队列是一个，不是每题一个（L42）。但**这个数目前没有任何接口返回**：`GET /match` 只给状态和局数，排队位次是留给以后某个界面的查询，不是契约的一部分。写在这里是因为它对理解排序有用（L20 的「卡住」要靠它排查），不是承诺。

### 榜单（进行中 / 已结束）

```sql
-- 进行中：实时 ratings，只含打过有效局、且此刻没被冻结的人
SELECT u.username, r.value
FROM ratings r
JOIN users u ON u.id = r.user_id
WHERE r.problem_id = :problem
  AND NOT EXISTS (                      -- L46：被冻结的人不在榜上
    SELECT 1 FROM submissions s
     WHERE s.user_id = r.user_id
       AND s.problem_id = r.problem_id
       AND s.is_active = 1
       AND s.frozen_at IS NOT NULL)
  AND EXISTS (
    SELECT 1 FROM versus_records v JOIN records rec ON rec.id = v.record_id
     WHERE (v.player_a = r.user_id OR v.player_b = r.user_id)
       AND v.match_id IN (SELECT id FROM matches
                           WHERE problem_id = :problem)
       AND rec.state = 'finished'
       AND v.verdict NOT IN ('a_violation','b_violation'))
ORDER BY r.value DESC, r.user_id;

-- 已结束：冻结快照（快照里只有打过的人）
SELECT u.username, s.rating, s.rank, s.wins, s.losses, s.draws,
       s.forfeits, s.matches_played, s.last_game_at
FROM rating_snapshots s JOIN users u ON u.id = s.user_id
WHERE s.problem_id = :problem AND s.track = :track
ORDER BY s.rank;
```

**两个排序都要确定**：实时榜的 `user_id` 让同分时顺序稳定（不会每刷一次换个位置）；快照的 `rank` 在生成时就带 `user_id` 做第二键（架构设计 §3.5）。

**只列出至少打过一局有效局的人**（已定）。`EXISTS` 子查询实现这个过滤。

**快照也只含打过、且当时没被冻结的人**——生成快照的 SQL 要带同样的两条过滤：

```sql
INSERT INTO rating_snapshots
    (problem_id, user_id, track, rating, rank,
     wins, losses, draws, forfeits, matches_played, last_game_at, frozen_at)
SELECT :problem_id, r.user_id, r.track, r.value,
       ROW_NUMBER() OVER (ORDER BY r.value DESC, r.user_id),
       {wins_sql()}, {losses_sql()}, {draws_sql()},
       {forfeits_sql()}, {matches_played_sql()}, {last_game_sql()},
       :now
  FROM ratings r
 WHERE r.problem_id = :problem_id AND r.track = :track
   AND NOT EXISTS (被冻结条件，同实时榜)
   AND EXISTS (有效局条件，同上);
```

六段统计表达式全部来自 `versus/rules/membership.py`，和实时榜用的是**同一份代码**——不是抄一份相同的 SQL。

两条过滤必须和实时榜逐字一致，原因和下面那段一样：不一致就会在结束那一刻跳变。代码里全部共用一个模块（`versus/rules/membership.py` 的 `not_frozen_sql`、`has_effective_game_sql` 和六个统计表达式），测试 `test_the_frozen_ladder_matches_the_live_one_row_for_row` 守着这个等式——逐行比、逐字段比，不只是比成员。

**快照里的冻结是照相，不是视图**（L46）。结束那一刻正被冻结的人不在快照里；之后重新提交、解冻，不会把他补进去；之后有人被冻结，也不会把已在快照里的人拿掉。

**零行快照检测不出来。** 「题目已结束」的判定是「`rating_snapshots` 里有没有这题的行」（L14）。如果结束瞬间所有上榜的人都被冻结，INSERT 写入零行，下一秒后台任务还会重试，题目一直读作 `ongoing`，直到有人重新提交。可见榜单两种情况下都为空，差别只有 `status`。要彻底修得加一个独立标记（新表或 `problems` 新列），那需要一次 schema 迁移——记为接受的限制。轨道之间独立，一条赛道卡在 `ongoing` 不影响另一条。

**实时榜另有一个接口**（L47）：`GET /api/problem/{id}/tracks/{track}/ladder/live` 永远返回实时榜，`/ladder` 仍在结束后返回快照。两个接口共用同一套成员规则，只是一个读 `ratings`、一个读 `rating_snapshots`。

**「打过」看的是 `versus_records.player_a / player_b`，不是 `matches.user_id`。** 这两者不是一回事：`matches.user_id` 是**发起这一局 match 的人**，而一局里的另一方只是被抽中的对手。一个从没排过队、但被反复抽中打满全场的人，在 `versus_records` 里每一局都有他，在 `matches` 里却一行都没有。

用 `matches.user_id` 过滤会有两个后果：实时榜把他算进去（它读 `versus_records`），冻结快照把他丢掉（它读 `matches`）——于是**题目结束的那一刻榜单会跳变**，而那一刻正是它变成最终结果的时候。实测确认过这个 bug（冻结后只剩发起者）。

所以两个查询必须用同一个条件：`(v.player_a = r.user_id OR v.player_b = r.user_id)`，`matches` 只在子查询里按 `problem_id` 限定，不带 `user_id`。

---

## 六、不变量

这些是「任何时候都必须成立」的条件。它们不是约束（数据库里有的已经用 CHECK / UNIQUE 表达了），而是**测试应该覆盖的断言**。

| # | 不变量 | 靠什么保证 |
|---|---|---|
| I1 | 一个人在同一条赛道上同时最多一个 `queued` 或 `running` 的 match（两条赛道可以各一个） | 唯一索引 `matches_one_active_per_user` |
| I2 | 一个人在一道题上最多一条 `is_active=1` 的提交 | 唯一索引 `submissions_one_active` |
| I3 | 一个 key 在库里最多出现一次 | 唯一索引 `records_key` |
| I4 | `records.state='finished'` 的**对战**记录，`versus_records.verdict` 非空 | **应用层**（跨表，CHECK 做不到）+ 测试 |
| I5 | 「有效局」= `state='finished'` 且 `verdict NOT IN ('a_violation','b_violation')` | 定义，测试据此断言 |
| I6 | 一个 match 的 `game_index` 不重复 | 应用层（建局时 = **已建的局数** + 1，含作废局） |
| I7 | **已结束的作废局**：`rating_*` 四列全为 NULL | 应用层（§4.6 不写） |
| I8 | **已结束的有效局**：`rating_*` 四列全非 NULL | 应用层（§4.5 第 5 步） |
| I8a | **未结束的记录**（`state` 为 created / dispatched）：`rating_*` 全为 NULL | 定义（还没结算） |
| I9 | 一局用的代码是**建局时**写进 `records.files` 的，重派不换 | 结构上保证：重派只更新 `records` 的派发字段 |
| I10 | `matches.status` 只可能按 §4.1 的箭头变化 | 应用层 |
| I11 | 冻结只影响那道题的那条赛道 | 应用层（`WHERE problem_id=? AND track=?`） |
| I12 | rating 更新是**零和**的：`Δa + Δb = 0` | Elo 公式 + 测试 |
| I13 | `verdict` 不可能和 `outcome.result` 不一致 | 生成列，物理上同源 |
| I14 | 每个 `finished` 的 `records` 行，如果是 `versus` 题，一定有一条 `versus_records` | **应用层**（建局时同一事务写入）+ 测试 |

**I7、I8、I8a 三条合起来说的是一件事**：一条 `versus_records` 行的 `rating_*` 只有两种合法状态——**全 NULL**（还没结算，或作废）或**全非 NULL**（已结算）。**不存在「一半填了」的中间状态。**

这条很容易在实现时破坏：比如结算事务里先更新 `rating_a_before` 再算分、算分时抛异常，就会留下半填的行。所以结算事务必须是原子的（§4.5），而测试要断言「不存在 `rating_a_after IS NULL` 但 `rating_a_before` 非空的行」。

**I4 和 I14 是这次拆表新引入的跨表不变量。** 拆表之后，数据库没法用 CHECK 跨表保证「`records` 有一行就一定有对应的 `versus_records` 行」。这只能靠：

- **建局时用一个事务同时插两张表**（§4.2）
- **测试断言**：跑完一轮之后，`SELECT COUNT(*) FROM records r LEFT JOIN versus_records v ON v.record_id=r.id WHERE v.record_id IS NULL` 必须是 0

这是拆表的真实代价，写在这里以免以后忘了。

---

## 七、被删掉的表和字段，以及为什么

| 删掉的 | 为什么 |
|---|---|
| `evaluations` 表 | 改名并入 `records`。`evaluation` 和 `record` 是同一个东西，两个名字会造成两套说法 |
| `game_records` 表（一局两行） | 纯粹的对局视图。胜败、颜色、delta 全部可以算出来 |
| `record_outcomes` 表 | 评测数据直接放 `versus_records.outcome` 一列。拆表唯一的理由是性能，而这里没有性能问题 |
| `records.refuses` 字段 | 从 `refusals` 表数出来，而且那里还有时间戳，信息更全 |
| `matches.games_completed` | 从 `versus_records` 数出来 |
| `ratings.games_played` | 同上（= `wins + losses + draws`）。**`rating_snapshots` 的那几列是例外**：快照是最终结果的完整副本，战绩必须一起冻，见 §`rating_snapshots` |
| `versus_records.verdict` 的独立写入 | 改成生成列，从 `outcome` 自动派生 |
| `players` 之类的中间表 | 一局只有两个人，`player_a` / `player_b` 两个外键足够 |
| **`records.player_a/b`、`match_id`、`outcome`、`verdict`、`rating_*`** | **2026-11-19 拆到 `versus_records`。它们只在对战题里有意义，不该出现在所有题型共用的派发表里** |

### 仍然保留的冗余，以及它们的理由

本文没有「有意的冗余」——只有两个字段是**算不出来**而不是冗余：

| 字段 | 为什么算不出来 |
|---|---|
| `records.dispatches` | 没有派发历史表 |
| `records.sandbox_token_hash` | 最后一次派给谁只有当场知道 |

### 为什么不限重派次数

已定：基础设施失败**不限次数，一直阻塞**。所以 `records` 没有 `attempts` 上限字段，`dispatches` 只是诊断信息。一个坏题包会一直卡住队列，由 L20 的手动处理解决。

---

## 八、规模估算

按 ≤20 人（U1）、每题每赛道一个池：

| 表 | 一年后的量级 |
|---|---|
| `users` | 20 行 |
| `problems` | 个位数 |
| `submissions` | 几百行（每次改代码一行） |
| `matches` | 几千行（10 局一次） |
| `records` | 几万行（match × 10） |
| `refusals` | 很少 |
| `sessions` | 几十行（过期清理） |

`records` 是唯一会持续增长的表。几万行、每行几百字节，SQLite 完全不需要优化。

**库文件不能放在 9p / 网络挂载上。** 锁和 WAL 在 9p 上不可靠。

---

## 九、还没定的

| # | 问题 | 什么时候需要 |
|---|---|---|
| 1 | 清理策略：登录态过期行、`refusals` 的老记录留多久 | 上线前 |
| 2 | `outcome` 超过某个大小是否报警 | 出现第一道大判决书的题时 |
| 3 | 备份方式 | 上线前 |
| 4 | 多语言提交（E1 只允许 Python） | 出现第二道题时 |
| 5 | ~~榜单是否只包含「有激活提交的人」~~ → **已定**：至少打过一局有效局，且当前未被冻结（L46）；「有激活提交」是候选池的规则，不是榜单的 | 已解决 |
| 6 | 冻结后是否需要「申诉 / 解冻」的运维动作 | 第一次真正发生违规时 |
| 7 | ~~结束快照的触发时机~~ → **已定**：每秒检查一次（`tick_seconds`），不是精确调度 | 已解决 |