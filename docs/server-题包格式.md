# 题包格式

> 2026-11-19。一道题在磁盘上长什么样、`meta.json` 有哪些字段、Server 启动时怎么加载。
>
> 上游：`docs/决议台账.md` B1–B6、E11 / E11a、`heurena-execution/heurena-sandbox/docs/Judge怎么写.md`。

---

## 一、目录形状

```
problems/
└── gomoku/                    ← 目录名 = 题目 id
    ├── meta.json              ← 必需
    ├── statement.md           ← 必需，题面（文件名由 meta 指定）
    ├── judge.py               ← 必需，Judge 入口（文件名由 meta 指定）
    ├── template.py            ← 可选，示范框架
    └── test_interactive.py    ← 可选，交互测试
```

**题目 id = 目录名。** `meta.json` 里不写 id。这样不会出现「目录叫 gomoku、meta 里写 chess」的情况，加题只要放目录。

**目录名必须匹配 `^[A-Za-z0-9_-]{1,64}$`。** 不匹配的目录被忽略，记一条警告日志。理由：id 会进 URL 和数据库主键，限制字符集省去一堆转义问题。

**目录里可以有任意多个文件。** 除了 `meta.json` 里明确引用的，其余文件都会被一起打包下发给判题机（见 §四）。

---

## 二、`meta.json`

### 2.1 完整字段

```json
{
  "title": "五子棋",
  "kind": "versus",
  "statement": "statement.md",
  "judge": "judge.py",
  "startsAt": "2026-11-20T00:00:00Z",
  "endsAt": "2026-12-20T00:00:00Z",
  "estimatedDurationMs": 60000,
  "totalMemoryMb": 512,
  "resources": ["template.py", "test_interactive.py"],
  "tracks": [
    { "id": "ai",    "name": "AI 赛道",
      "rule": "不限制写法。" },
    { "id": "human", "name": "人类赛道",
      "rule": "只允许人类亲手编写代码。可以和 AI 讨论，但不能让 AI 生成。" }
  ]
}
```

| 字段 | 类型 | 必需 | 含义 |
|---|---|---|---|
| `title` | string | ✅ | 显示在题目列表和题目页 |
| `kind` | string | ✅ | 题目类型。v1 只有 `"versus"`（对战题）。**这个字段决定平台怎么组织对局数据**——见 §2.4 |
| `statement` | string | ✅ | 题面文件名（相对题目目录）。**Markdown 原文**，Server 不转换 |
| `judge` | string | ✅ | Judge 入口文件名。下发时作为 `entry` |
| `startsAt` | string | ✅ | ISO-8601 UTC。开始时间 |
| `endsAt` | string | ✅ | ISO-8601 UTC。结束时间。**写入数据库后不修改**（L15） |
| `estimatedDurationMs` | integer | ✅ | 预估一次评测要多久（E11）。Server 据此算 `killLimits.wallMs = 2 × 这个值`（E9） |
| `totalMemoryMb` | integer | ✅ | 整个评测的内存上限（E11a）。**原样传给判题机，不乘余量** |
| `resources` | array of string | ❌ | 资源包文件列表（B3a）。不写就是没有资源 |
| `statsTags` | array of string | ❌ | 本题 judge 可能打出的标签词汇（L61）。统计接口用它做零填充，让每个声明的标签都出现在响应里。不写就不填充 |
| `view` | string | ❌ | 前端渲染脚本（L57）。一个 JavaScript 模块，导出 `render(data, options)`。经 `GET /problems/{id}/view.js` 发出；不写就是这道题没有可视化 |
| `tracks` | array of object | ❌ | 赛道列表（L48）。不写就是一条 `{"id":"main","name":"默认"}` |

**`tracks` 每项的字段**：

| 字段 | 类型 | 必需 | 含义 |
|---|---|---|---|
| `id` | string | ✅ | 赛道标识，匹配 `^[a-z][a-z0-9_-]{0,15}$`，同一题内不重复 |
| `name` | string | ❌ | 显示名；不写等于 `id` |
| `rule` | string | ❌ | 这条赛道的规则文字，显示在题目页上。完整规则写进题面 |

最多 4 条。**赛道是独立竞赛**：每条赛道有自己的提交、rating、候选池、匹配和榜单，共用题面、judge、起止时间。人类赛道那条「只能人类自己写」是**荣誉制**——平台不检测代码来源，也不阻止同一个人两条赛道都参赛。

**`tracks` 写入数据库后不修改**（和 `endsAt` 同一条规则）：增加或删除赛道会让已有的 match 和 rating 指向一个不存在的赛道。改名或改 `rule` 是允许的，因为是纯显示。

### 2.2 不在这的字段

| 不写 | 为什么 |
|---|---|
| `id` | 等于目录名 |
| `fingerprint` | 由 Server 算，不存在题包里 |
| 玩家数 | v1 固定 2（对战题） |
| 语言 | v1 固定 Python（E1） |
| 每个 Player 的限额 | **Judge 自己决定**（E11b）。Server 只给总预算 |
| 任何 Judge 内部逻辑 | 黑箱（S2） |

### 2.3 校验规则

启动加载时逐条检查。**任何一条不满足，这个题目被跳过（记错误日志），不影响其他题目，也不影响 Server 启动。**

理由：一道题配错了不该让整个平台起不来。但如果所有题都加载失败，Server 起来也没用——所以要在日志里显眼。

| 检查 | 失败时的日志 |
|---|---|
| 目录名匹配 `^[A-Za-z0-9_-]{1,64}$` | `problem dir ignored: bad name` |
| `meta.json` 存在且是合法 JSON | `problem <id>: meta.json missing / invalid` |
| 所有必需字段存在且类型正确 | `problem <id>: meta.json missing field <name>` |
| `kind == "versus"` | `problem <id>: unsupported kind <kind>` |
| `statement` 指向的文件存在 | `problem <id>: statement file not found` |
| `judge` 指向的文件存在 | `problem <id>: judge file not found` |
| `resources` 里每个文件存在 | `problem <id>: resource file not found: <name>` |
| `endsAt > startsAt` | `problem <id>: endsAt must be after startsAt` |
| `estimatedDurationMs > 0` | `problem <id>: estimatedDurationMs must be positive` |
| `totalMemoryMb > 0` | `problem <id>: totalMemoryMb must be positive` |
| 文件名不含 `/`、`\`、NUL，不是 `.` / `..` | `problem <id>: illegal filename <name>` |
| `view` 指向的文件存在（如果声明了） | `problem <id>: view file not found` |
| `tracks` 是非空数组、不超过 4 项 | `problem <id>: tracks must be a non-empty list` / `at most 4 tracks` |
| 每个 `tracks` 项的 `id` 合法且不重复 | `problem <id>: track id must match …` / `duplicate track id` |

**最后一条和 S56 是同一个规则。** 文件名来自题包作者（也就是你），但它会进判题机的临时目录路径，校验是免费的。

**深层路径**：`statement` / `judge` / `resources` 里能不能写 `subdir/file.md`？

**不能。** 文件名必须是扁平的（不含 `/`）。理由和 S56 一致——判题机那边 `files` 的键也不允许 `/`（协议设计 §六·补）。题目目录里的子目录**不会**被打包下发。

### 2.4 `kind` 决定平台怎么组织对局数据

`kind` 不是给自己看的标签，它是**表结构的前提条件**。

| 对战题 `"versus"`（v1 唯一支持） | 以后可能的其他类型 |
|---|---|
| 一局两方，各一份代码 | 单人提交 → 一个分数（AHC 那种，X1a 暂缓） |
| `versus_records.player_a` / `player_b` 两个外键 | 需要不同的行结构 |
| 一次 match 打 10 局（L5） | 可能一次提交、多个 case（E2–E5 那套） |
| rating 是人对人 | 可能根本不需要 rating |
| `verdict` 五个值 | 可能是「分数」而不是「谁赢」 |

**所以 `versus_records` / `matches` / `ratings` 这三张表是「对战题」的表。** 加一种非对战类型时，不能指望复用它们——它有自己的子表。`problems.kind` 就是那道分界线。

**`records` 表本身和题型无关**：它只存派发层（`state`、`key`、`deadline_at`、`seed`），所有题型都需要。加新题型时这套派发代码一行不改。这是 2026-11-19 拆表的直接理由。

**现在只接受 `"versus"`。** 其他值在加载时被拒绝（`unsupported kind`），数据库里的 CHECK 也只允许这一个值。这是有意的：加类型的人必须先想清楚那个类型的对局数据长什么样，而不是让它悄悄混进现有的表。

**这和 `records.seed` 是两回事**：`kind` 说「这是一道对战题」，所以平台知道「有两个参与方」；但平台仍然不知道「谁执黑」——那是 Judge 的事。前者是平台自己的概念，后者是游戏的规则。

如果将来需要多文件组织，先把协议改了再说。

---

## 三、加载流程

启动时执行一次：

```
1. 列出 problems/ 下的所有目录
2. 对每个目录：
   a. 校验目录名
   b. 读 meta.json、校验字段
   c. 校验引用的文件都存在、文件名合法
   d. 算指纹（§四）
   e. 查数据库：这个 id 存在吗？
      - 不存在 → INSERT（新题）
      - 存在且指纹相同 → 什么都不做
      - 存在且指纹不同 → UPDATE，并记一条警告日志
   f. 校验 endsAt 没被改过（见 §3.1）
3. 数据库里有、但磁盘上没有的题目 → 记警告，不删除
```

### 3.1 `endsAt` 不可修改（L15）

L15 说「结束时间不可修改（写下就不能改）」。实现方式：

**第一次加载时把 `endsAt` 写进数据库；之后每次加载，如果 meta.json 里的 `endsAt` 和数据库里的不同，拒绝这个题目并记错误。**

```
problem gomoku: endsAt changed from 2026-12-20 to 2027-01-15; refusing to load
```

要真的改结束时间，只能手动改数据库。这是 L15 的直接后果。

**其他字段可以改**（标题、题面、预算、Judge 代码），改了就是改了，记日志即可。代价是 rating 混着旧规则算（B4a 已接受）。

### 3.2 磁盘上没有、数据库里有

**不删除。** 记一条警告：

```
problem chess: in database but not on disk; left untouched
```

理由：可能是你临时把目录移走了（想删题、或者改名），不该让 Server 顺手把数据和 rating 全删掉。真要删，手动处理。

**后果**：`GET /api/problems` 会列出它，但题目页打不开（没有题面）。这是个不一致状态，日志里明确说了。

如果要避免这种不一致，一种做法是在 `problems` 表加一个 `available` 列。**v1 不加**——题目数量是个位数，看日志就够了。

---

## 四、指纹

### 4.1 算法

```
1. 递归列出题目目录下所有文件（含 meta.json 自己）
2. 只取相对路径，按字节序排序
3. 对每个文件：
   digest_i = SHA-256(相对路径的 UTF-8 字节 + b"\0" + 文件内容)
4. 总指纹 = SHA-256(拼接所有 digest_i 的字节)
```

**为什么把路径也纳入哈希**：只hash内容的话，把 `a.py` 改名成 `b.py` 指纹不变。而文件名是会被下发到判题机的，改名是实质变更。

**为什么用 `\0` 分隔**：这是一个不可能出现在路径里的字节，避免「路径 + 内容」的拼接边界被构造出来。

### 4.2 指纹变了意味着什么

| 情况 | 指纹 | Server 反应 |
|---|---|---|
| 改了 Judge 代码 | 变 | 允许，记日志 |
| 改了题面文字 | 变 | 允许，记日志 |
| 改了预算 | 变 | 允许，记日志 |
| 加了资源文件 | 变 | 允许，记日志 |
| 什么都没改 | 不变 | 什么都不做 |

**没有任何情况下因为指纹变化而拒绝加载。** 只有 `endsAt` 的变化会被拒绝。

早期设计（B2）说「指纹不符拒绝启动」，那是在「题包不常改」的前提下的选择。实际使用中改题面、调预算都很常见，每次都要动数据库太麻烦。**以本节为准。**

---

## 五、下发给判题机的内容

建一局比赛时，Server 要把「Judge 代码 + 双方 Player 代码」打包进派发信封：

```jsonc
{
  "evaluationId": "42",           // records.id 的字符串形式
  "key": "k-9d2c",                // 每次派发新的
  "files": {
    "judge.py": "<judge 文件的完整内容>",
    "player_a.py": "<a 方的代码>",
    "player_b.py": "<b 方的代码>",
    "template.py": "<资源文件，如果 Judge 要用>",
    "heurena.json": "{\"seed\":\"9f3c8a...\"}"
  },
  "entry": "judge.py",
  "killLimits": {
    "wallMs": 120000,             // 2 × estimatedDurationMs（E9）
    "memMb": 512                  // totalMemoryMb，原样（E11a）
  },
  "maxPlayers": 2                 // 来自 records.players，建局时由题型填入
}
```

### 5.1 打包规则

| 来源 | 打包成什么 |
|---|---|
| `judge` 指向的文件 | 用**原文件名**作键（比如 `judge.py`） |
| 题目目录里其他所有文件（除 `meta.json`） | 用原文件名作键 |
| `player_a` 那一方的代码 | **固定叫 `player_a.py`** |
| `player_b` 那一方的代码 | **固定叫 `player_b.py`** |
| 平台生成的每局数据 | **固定叫 `heurena.json`**（见 §5.3） |

**`player_a` / `player_b` 只是两个参与方的标签**，不代表先手、不代表颜色。那是 Judge 根据种子自己决定的。

**题目目录里的文件全部下发**，不只是 `resources` 里列的那些。理由：Judge 可能需要任何文件（比如内置的棋盘逻辑），让作者维护一份「要下发的清单」是多余的负担。64 MB 的上限（S49）远远够。

**`meta.json` 本身不下发**——判题机不需要知道题目的元数据。

**`statement` 文件也不下发**——Judge 不需要看题面。但它是目录里的一部分，所以实际上会被上面的规则带下去。要排除它吗？

**不排除。** 多一个几十 KB 的 Markdown 文件不会有什么影响，而「排除规则」本身是一个容易写错的东西。简单优先。

### 5.2 文件名冲突

如果题目目录里有一个文件叫 `player_a.py`、`player_b.py` 或 `heurena.json`，而 Server 又要写同名文件——冲突。

**加载时就检查**：题目目录里不允许出现这三个文件名。发现就拒绝这个题目加载。

```
problem gomoku: reserved filename heurena.json
```

### 5.3 `heurena.json`：平台给 Judge 的信

```json
{ "seed": "9f3c8a1b2d4e5f60718293a4b5c6d7e8" }
```

| 字段 | 含义 |
|---|---|
| `seed` | 这一局的随机种子，32 个十六进制字符 |

**`seed` 的生命周期**：

1. 建局时生成（`secrets.token_hex(16)`），存进 `records.seed`
2. 每次派发都带上同一个值
3. **重派时不变**——同一局跑几遍，游戏内的随机决定都一样

**Judge 怎么用它**：

```python
import json, random
meta = json.load(open("heurena.json"))
rng = random.Random(meta["seed"])

if rng.random() < 0.5:
    first, second = "a", "b"
else:
    first, second = "b", "a"
```

**平台不知道 Judge 拿它做什么。** 五子棋用它决定谁先手；另一道题可能用它生成初始局面、或者决定天气。平台只负责「每局一个、重派不变」。

**为什么是文件而不是派发信封的字段**：派发信封的字段是执行层协议规定的（`协议设计.md` §3.1），加字段要改执行层。而 `files` 本来就是自由的映射——往里面放一个文件，不需要碰协议。将来平台要告诉 Judge 更多东西（这一局的时限、题目 id 等），往这个 JSON 里加字段即可。

### 5.4 Judge 的返回：五个值，方向必须对

L38 规定 Judge 的返回是一个对象，必须含 `result`，值只能是：

| 值 | 意思 | 平台会做什么 |
|---|---|---|
| `a_win` / `b_win` | a 方 / b 方赢 | 结算 rating |
| `draw` | 平局 | 结算 rating |
| `a_violation` / `b_violation` | **a 方 / b 方**代码不符合题目规范 | 作废这一局，**冻结被指的那一方**，中止**那个人**的 match |

`a` / `b` 是平台给两份提交的标签（`player_a.py` / `player_b.py`），不是「先手/后手」，也不是「黑/白」。Judge 负责把它自己的游戏概念翻译成 a/b——五子棋的黑白、象棋的红方黑方，都只存在于 Judge 里。

**`*_violation` 的方向是最容易写反的一处，写反的代价很具体：**

- 正确：违规的人被冻结提交、他的 match 被中止
- 写反：**无辜的人被冻结、他的 match 被中止，而真正违规的人继续比赛**

这个 bug 真的发生过一次——五子棋 Judge 的违规分支写成了 `"b_violation" if current == "a" else "a_violation"`，把刚落下那一子的一方判成了对方。同一函数里「连五」和「弃权」两个分支都是对的，只有这一处反了，而且 `reason` 字段写的是正确的一方——所以同一条返回里 `result` 和 `reason` 互相矛盾。发现方式是拿一个会下重复位置的玩家跑真判题机，服务器把责任归给了没作弊的人。

**写作建议**：三个分支（赢、弃权、违规）用同一个方向表达式，别手写两遍。五子棋现在的写法是：

```python
"a_violation" if current == "a" else "b_violation"
```

`current` 永远是「刚刚行动的那一方」，和 `"a_win" if current == "a" else "b_win"` 完全同构。写完之后对一遍：凡是提到某一方的分支，条件里出现的是不是同一个变量。

回归测试在 `tests/test_gomoku_judge.py`，它不启动 sandbox——Judge 的 `play()` 是纯函数，用假 handle 就能驱动，所以这类方向错误可以在一秒内测出来。

---

## 六、一局的完整数据流

```
题包目录
   │
   │ 启动时：校验、算指纹、写 problems 表
   ▼
problems 表（元数据 + 指纹）
   │
   │ 建局时：读两个 submission 的 code
   ▼
records 表（seed）
versus_records 表（双方提交 id、match_id）
   │
   │ 派发时：读题目目录、读两份代码、组装 files
   ▼
判题机（执行层，黑箱）
```

**题目目录每次派发都要重新读。** 不缓存文件内容。理由：题目目录里不到十个文件、总共几十 KB，读一次是微秒级；而缓存意味着「改了文件但没重启」时行为不可预测。

（如果哪天文件大到值得缓存，再加。现在不需要。）

---

## 七、一份完整的例子

`problems/gomoku/meta.json`：

```json
{
  "title": "五子棋",
  "kind": "versus",
  "statement": "statement.md",
  "judge": "judge.py",
  "startsAt": "2026-11-20T00:00:00Z",
  "endsAt": "2026-12-20T00:00:00Z",
  "estimatedDurationMs": 60000,
  "totalMemoryMb": 512,
  "resources": ["template.py", "test_interactive.py"],
  "tracks": [
    { "id": "ai",    "name": "AI 赛道",
      "rule": "不限制写法。" },
    { "id": "human", "name": "人类赛道",
      "rule": "只允许人类亲手编写代码。可以和 AI 讨论，但不能让 AI 生成。" }
  ]
}
```

`problems/gomoku/` 目录内容：

```
meta.json
statement.md          ← 题面，Markdown
judge.py              ← Judge，必须有 shebang（S61）
template.py           ← 示范框架
test_interactive.py   ← 交互测试
```

启动后数据库里：

```
problems 表
id           = "gomoku"
title        = "五子棋"
kind         = "versus"
statement_path = "statement.md"
judge_path   = "judge.py"
starts_at    = "2026-11-20T00:00:00Z"
ends_at      = "2026-12-20T00:00:00Z"
estimated_duration_ms = 60000
total_memory_mb = 512
fingerprint  = "<64 个十六进制字符>"
loaded_at    = "2026-11-19T10:00:00Z"
```

建一局时下发的 `files`：

```
judge.py            ← 题目目录的 judge.py
statement.md        ← 题目目录的 statement.md（顺带）
template.py         ← 题目目录的 template.py
test_interactive.py ← 题目目录的 test_interactive.py
player_a.py         ← a 方的代码
player_b.py         ← b 方的代码
heurena.json        ← {"seed": "..."}
```

`killLimits` = `{ "wallMs": 120000, "memMb": 512 }`

---

## 八、还没定的

| # | 问题 | 什么时候需要 |
|---|---|---|
| 1 | 题目目录里能不能有子目录 | 需要组织多文件时（要同时改判题机协议） |
| 2 | 是否需要「题目下线」的显式操作（而不是把目录移走） | 想删题时 |
| 3 | `problems` 表要不要 `available` 列来标记「磁盘上没了」 | 出现第一次不一致时 |
| 4 | 资源包要不要按用户区分（比如每人的初始代码不同） | 出现需要时 |