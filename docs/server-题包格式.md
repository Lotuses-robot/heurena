# 题包格式

> 2026-11-19 起草；2026-11-25 补 §5.1 的下发范围、§5.5–5.7 的返回契约、§八–§十（Judge 的约定、本地怎么试、已知坑）。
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
    ├── demo.py                ← 可选，示范玩家（同时进 resources）
    ├── renju.py               ← 可选，Judge 引用的规则模块
    └── view.js                ← 可选，前端渲染脚本（meta 里声明 view）
```

**目录里所有文件（除 `meta.json`）都会下发给判题机**，不只是 `resources` 里列的。**必须是 UTF-8 文本**——二进制文件能过加载，到派发时才 `UnicodeDecodeError`（§十第 7 条）。

**题目 id = 目录名。** `meta.json` 里不写 id。这样不会出现「目录叫 gomoku、meta 里写 chess」的情况，加题只要放目录。

**目录名必须匹配 `^[A-Za-z0-9_-]{1,64}$`。** 不匹配的目录被忽略，记一条警告日志。理由：id 会进 URL 和数据库主键，限制字符集省去一堆转义问题。

**目录里可以有任意多个文件。** 除了 `meta.json`，其余文件都会被一起打包下发给判题机（见 §5.1）。

---

## 二、`meta.json`

### 2.1 完整字段

```json
{
  "title": "五子棋（连珠）",
  "kind": "versus",
  "statement": "statement.md",
  "judge": "judge.py",
  "startsAt": "2026-11-19T00:00:00Z",
  "endsAt": "2027-06-01T00:00:00Z",
  "estimatedDurationMs": 40000,
  "totalMemoryMb": 1152,
  "languageMemMb": {"cpp": 512, "c": 512},
  "resources": ["demo.py", "renju.py"],
  "view": "view.js",
  "statsTags": ["black_win", "black_lose", "white_win", "white_lose"],
  "tracks": [
    { "id": "ai",    "name": "AI 赛道",
      "rule": "不限制写法。可以用 AI 辅助，也可以让 AI 从头写。" },
    { "id": "human", "name": "人类赛道",
      "rule": "只允许人类亲手编写代码。可以和 AI 讨论，但不能让 AI 生成代码。这是荣誉制：平台不检测代码来源。" }
  ]
}
```

| 字段 | 类型 | 必需 | 含义 |
|---|---|---|---|
| `title` | string | ✅ | 显示在题目列表和题目页 |
| `kind` | string | ✅ | 题目类型。v1 只有 `"versus"`（对战题）。**这个字段决定平台怎么组织对局数据**——见 §2.4 |
| `statement` | string | ✅ | 题面文件名（相对题目目录）。**Markdown 原文**，Server 不转换 |
| `judge` | string | ✅ | Judge 入口文件名。下发时作为 `entry` |
| `startsAt` | string | ✅ | ISO-8601 UTC。开始时间。**格式不校验**——只做字符串比较，见 §十第 8 条 |
| `endsAt` | string | ✅ | ISO-8601 UTC。结束时间。**写入数据库后不修改**（L15） |
| `estimatedDurationMs` | integer | ✅ | 预估一次评测要多久（E11）。Server 据此算 `killLimits.wallMs = 2 × 这个值`（E9） |
| `totalMemoryMb` | integer | ✅ | 整个评测的内存上限（E11a）。**原样传给判题机，不乘余量**。Judge 读不到它——`meta.json` 不下发（§5.1）。**开放编译语言时它必须 ≥ 2 × 每玩家 + 64**：编译语言每玩家 512，两个玩家同时编译共享一个 cgroup，所以两项题包都取 1152 |
| `languageMemMb` | object | ❌ | 题包接受的每语言每玩家内存上限，如 `{"cpp": 512, "c": 512}`。**只给 `--check-pack` 看**，不下发、不改变运行。不写就用内置缺省值 `{"cpp": 512, "c": 512}`——所以没声明的题包照样会被查出预算不够。这个字段存在的原因：语言层的调整在另一个仓库（`heurena-sandbox/languages.py`），Server 不能 import 它（§5.2） |
| `resources` | array of string | ❌ | **只影响 `GET /resources` 列出什么**。不决定 Judge 收到什么——目录里除 `meta.json` 外全下发（§5.1） |
| `statsTags` | array of string | ❌ | 本题 judge 可能打出的标签词汇（L61）。统计接口用它做零填充，让每个声明的标签都出现在响应里。不写就不填充。**没声明的标签仍然会出现**，只是第一次发生之前不在响应里 |
| `view` | string | ❌ | 前端渲染脚本（L57）。一个 JavaScript 模块，导出 `render(data, options)`。经 `GET /api/problem/{id}/view.js` 发出；不写就是这道题没有可视化 |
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

**后果**：`GET /api/problem` 会列出它，但题目页打不开（没有题面）。这是个不一致状态，日志里明确说了。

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

**`meta.json` 不下发。** 判题机不需要知道题目的元数据。

**后果：Judge 在判题机里读不到自己的预算。** `estimatedDurationMs` 和 `totalMemoryMb` 只在 `meta.json` 里，而它不在 Judge 的目录里。所以「平台给了我多少时间/内存，我打算怎么花」这笔账，Judge 只能把数字写死在代码里——五子棋的 `LIMITS`（每方 10 秒 CPU、256 MB）就是这么来的，它和 `meta.json` 的 `totalMemoryMb: 1024` 是**两个手写的数字，没有任何机制保证它们对得上**。

五子棋的 Judge 里有 `total_memory_mb()` / `evaluation_wall_ms()` 两个函数专门读 `meta.json`。**它们只在单测里能用**——测试把模块的 `__file__` 指向真实题包目录，所以读得到；真到判题机上跑，`open("meta.json")` 直接 `FileNotFoundError`。**不要在生产路径上调它们。**

**`statement` 会下发。** 它不需要，但它是目录里的普通文件，而上面的规则是「除 `meta.json` 外全下发」。要排除它吗？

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

### 5.5 返回里必须有什么（**最容易漏的一节**）

L38 只说了 `result`。平台实际要求**四样**，`result` 只是其中一个：

| 字段 | 类型 | 缺了会怎样 |
|---|---|---|
| `result` | 五个值之一 | 拒绝 |
| `reason` | **非空字符串** | **拒绝**（L60：理由要能跨题统计） |
| `aTags` | 字符串数组（可空） | **拒绝**（L61/L64：按提交累计标签） |
| `bTags` | 字符串数组（可空） | **拒绝** |

`reason` 和 `aTags`/`bTags` 都是 **v1 后期加进契约的**，早期写的 Judge 没有它们。**「服务器返回 500」是缺字段的唯一症状**，而且不会告诉你缺的是哪个——见下面 §5.6。

`reason` 是题包自己的词汇（`five_in_a_row`、`reversed:foul`），平台只数不解释。它必须是**非空字符串**，空串能过类型检查。

`aTags` / `bTags` 各描述**自己那一侧**。平台把它们记到那一侧的提交上（L64），所以方向写反和 `result` 写反一样糟。可以给空数组，但数组本身必须在。

### 5.6 缺字段不会报「缺字段」，它会挂住整局

这是本节存在的理由。Judge 少给一个 `reason`，发生的事是：

1. `/api/sandbox/result` 里 `parse_outcome` 抛 `OutcomeError`
2. `OutcomeError` 是 `ValueError` 的子类，而 **app 只注册了 `ApiError` 一个异常处理器**
3. 于是 FastAPI 回 500，**整个事务回滚** —— `records.finish()` 刚写的 `state='finished'` 也一起没了
4. 记录**还是 `dispatched`，key 还有效**
5. Sandbox 看到 500，按「值得重试」处理，重发 5 次（1/2/4/8/16 秒），全 500
6. Sandbox 放弃，**这条记录没人再管**
7. 等到 `deadline_at`（评测墙钟 + 30 秒宽限，gomoku 是 110 秒）到期，调度器把它 `reclaim` 回 `created`，**同一个 Judge 再来一次**
8. 回到第 1 步。`_failure_streak` 数的是 `outcome IS NULL`，而这条记录**根本没 finish**，所以连「连续失败 3 次就掀桌」都触发不了

实测（2026-11-25，`TestClient` + 内存库）：缺 `reason` 或缺 `aTags` 都回 500，记录停在 `state='dispatched'`、`verdict IS NULL`。

**所以出题时最容易踩的坑不是判错，是让整个 match 卡住不动，而且日志里只有 HTTP 500。**

`tests/fixtures/gomoku/judge.py`（e2e 和 probes 用的那个）**就没有 `aTags`**。真判题机跑它，第 7 步会一直循环。

### 5.7 `outcome.data`：题包给前端的部分

平台只读 `result` 去结算，`data` 原样存下来、原样转发（L57）。**平台不检查 `data` 里有什么，也不保证它符合任何形状。**

题包用 `meta.json` 的 `view` 声明一个渲染脚本，前端 `GET /api/problem/{id}/view.js` 拿到它、动态 import、调用 `render(data, options)`。渲染脚本读哪些字段，就是题包和它的 Judge 之间的私下约定——平台不知道。

所以：

- **`data` 里的字段名和 `view.js` 里读的必须一致。** 这里没有类型检查，字段名拼错的表现是「图上是空的」，不报错。
- **`data` 必须是一个对象。** 不是对象的 `data` 会被 `game_detail` 静默丢掉，前端拿到一局没有可视化的对局。
- **两处 `data` 要一起看**：`versus_records.outcome` 里的是全文，接口返回的是 `outcome.data`。`seed`、`players`、`stderrTail` 永远不出库（api.md §四）。

五子棋的 `view.js` 读这些字段：`board`、`moves`、`black`、`timing`、`endReason`、`foul`、`violator`、`deathStatus`、`detail`。**其中 `foul` 现在的写法读不到**——reverse 包把形状放进了 `extra["foul"]`（顶层），而 `view.js` 读的是 `data.foul`，顶层那个不会进 `data`。这类不一致不会报错，只会少一行显示。

### 5.8 一张出题自检表

写完一个 Judge，逐条对：

| 检查 | 怎么验 |
|---|---|
| `main()` 是裸调，没有 `__main__` 守卫 | `judge_loader.load_judge()` 能载入（§8.1） |
| 每条 `finish` 的 outcome 都有 `result` / `reason` / `aTags` / `bTags` | 所有返回点都走同一个 `outcome()` 构造函数，别手拼 dict |
| `*_violation` 指的人是对的 | 拿一个会违规的玩家跑 `play()`，检查谁被点名（§5.4） |
| `data` 里的字段名和 `view.js` 读的一致 | 两边对一遍字段清单（§5.7） |
| 每方 `wallMs + 上报开销 < 2 × estimatedDurationMs` | `tests/test_renju_limits.py` 的两个断言，套到自己的包上 |
| 每方 `memMb × 2 + Judge 余量 < totalMemoryMb` | 同上 |
| 每种编译语言的每玩家 `× 2 + 64 ≤ totalMemoryMb` | `--check-pack` 按 `languageMemMb`（缺省 `{"cpp": 512, "c": 512}`）各算一次 |
| `statsTags` 覆盖 Judge 会打出的所有标签 | `_tags()` 的取值集合和 `meta.json` 对一遍 |
| 题面对玩家说的话，Judge 真的做到了 | 特别是「可以 import xxx」这种（§8.2） |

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

`problems/gomoku/meta.json`（**照抄现在的真实文件**）：

```json
{
  "title": "五子棋（连珠）",
  "kind": "versus",
  "statement": "statement.md",
  "judge": "judge.py",
  "startsAt": "2026-11-19T00:00:00Z",
  "endsAt": "2027-06-01T00:00:00Z",
  "estimatedDurationMs": 40000,
  "totalMemoryMb": 1152,
  "languageMemMb": {"cpp": 512, "c": 512},
  "resources": ["demo.py", "demo.cpp", "renju.py"],
  "tracks": [
    { "id": "ai",    "name": "AI 赛道",
      "rule": "不限制写法。可以用 AI 辅助，也可以让 AI 从头写。" },
    { "id": "human", "name": "人类赛道",
      "rule": "只允许人类亲手编写代码。可以和 AI 讨论，但不能让 AI 生成代码。这是荣誉制：平台不检测代码来源。" }
  ],
  "view": "view.js",
  "statsTags": ["black_win", "black_lose", "white_win", "white_lose"]
}
```

`problems/gomoku/` 目录内容：

```
meta.json
statement.md          ← 题面，Markdown，平台不转换
judge.py              ← Judge 入口，必须有 shebang（S61）
demo.py               ← 示范玩家，也进 resources
renju.py              ← 规则实现，Judge 和资源都用到
view.js               ← 前端渲染脚本，导出 render(data, options)
```

**两个包现在长这样**：

| | `gomoku` | `gomoku-reverse` |
|---|---|---|
| 棋盘 | 15×15 | 11×11 |
| 每方 CPU | 10 秒 | 5 秒 |
| 每方内存（Python） | 256 MB | 128 MB |
| 每方内存（C / C++） | 512 MB | 512 MB |
| `estimatedDurationMs` | 40000 | 20000 |
| `totalMemoryMb` | **1152** | **1152** |
| `resources` | `demo.py`、`demo.cpp`、`renju.py` | 同左 |

两个包的 `statsTags` 都只声明了四个（`black_win` / `black_lose` / `white_win` / `white_lose`），但 Judge 实际能打出**十个**——`*_draw`、`*_violation`、`*_no_contest` 都不在声明里。

**这不是 bug，但要知道后果**：`stats` 接口会零填充声明的标签，所以那六个只在真发生过之后才出现。客户端如果按声明渲染固定行，平局和违规那几行会**在第一次发生之前不存在**。

启动后数据库里：

```
problems 表
id           = "gomoku"
title        = "五子棋（连珠）"
kind         = "versus"
statement_path = "statement.md"
judge_path   = "judge.py"
starts_at    = "2026-11-19T00:00:00Z"
ends_at      = "2027-06-01T00:00:00Z"
estimated_duration_ms = 40000
total_memory_mb = 1024
fingerprint  = "<64 个十六进制字符>"
loaded_at    = "2026-11-19T10:00:00Z"
```

建一局时下发的 `files`：

```
judge.py            ← 题目目录的 judge.py
statement.md        ← 题目目录的 statement.md（顺带）
demo.py             ← 题目目录的 demo.py
renju.py            ← 题目目录的 renju.py
view.js             ← 题目目录的 view.js（也给 Judge，虽然它不用）
player_a.py         ← a 方的代码
player_b.py         ← b 方的代码
heurena.json        ← {"seed": "..."}
```

`meta.json` **不在**里面。

`killLimits` = `{ "wallMs": 80000, "memMb": 1024 }`

---

## 八、Judge 里两条不成文但必须遵守的约定

这两条不在 `meta.json` 里，不在协议里，**但写错了就整道题不能用**。它们现在只存在于两个五子棋 Judge 的代码里。

### 8.1 `main()` 必须裸调，不能用 `if __name__ == "__main__":`

```python
main()          # ✅ 两个包都这么写
```

```python
if __name__ == "__main__":
    main()      # ❌ 单测会坏
```

**为什么**：Judge 是给沙箱 `exec` 的脚本，不是库。单测要 import 它拿纯函数（`play`、`_refine`、`_tags`），而 import 会跑 `main()` 打真沙箱。`tests/judge_loader.py` 的解法是**把源码末尾的 `main()` 字符串切掉**：

```python
source = source.rstrip()
if source.endswith("main()"):
    source = source[: -len("main()")]
```

切完之后，用守卫写法的那份源码剩下一个没有函数体的 `if`，`compile()` 直接 `SyntaxError: expected an indented block after 'if' statement`。

结果是：**任何遵守 Python 常规写法的新 Judge 都进不了测试**，而报错信息指向「守卫那一行」，不指向真正的原因。

修复方向（还没做）：`judge_loader` 改成注入一个假的 `__name__`，或者用 AST 找 `main()` 调用并替换成 `pass`。在那之前，出题**只能**写裸 `main()`。

### 8.2 玩家只有 `main.py`，没有别的文件

```python
box.spawn(name=side, files={"main.py": files[side]}, ...)
```

派发信封里给 Judge 的文件是 `player_a.py` / `player_b.py`，但 Judge **把内容读出来、以 `main.py` 的名字写进玩家的沙箱**。所以：

- 玩家提交的就是**一个文件**
- 题目目录里的 `renju.py` 之类**不会**跟着进玩家的目录
- 而且 spawn 用的是 `python3 -u -I main.py`，`-I` 会**把脚本目录从 `sys.path` 里拿掉**

**后果**：五子棋题面里那句「`renju.py` 是判题器用的规则实现，可以 import 来自检禁手」**做不到**。实测（2026-11-25）：`python -I main.py` 下 `import renju` → `ModuleNotFoundError`；就算把 `renju.py` 一起放进目录也一样，因为 `-I` 连当前目录都不加进 `sys.path`。玩家要自己写一行 `sys.path.insert(0, os.path.dirname(__file__))` 才 import 得到，而题面没教这个。

两个选择：

- **想让玩家 import**：Judge 里 spawn 时把资源文件也塞进 `files`，题面告诉玩家加那行 `sys.path`；或者 spawn 去掉 `-I`
- **不想让玩家 import**：把题面那句话删掉

现在是「题面说可以，实际做不到」——玩家照做，`ModuleNotFoundError` 在 import 阶段就退出，Judge 报 `forfeit:died` → `_refine` 判成 `a_violation`（`crashed`）→ **提交被冻结、match 被中止**。

---

## 九、本地怎么试

**先跑 `--check-pack`。** 它不需要服务器、不需要数据库、不需要 WSL，一次跑完所有静态检查：

```bash
PYTHONPATH=src .venv/bin/python -m heurena_server --check-pack problems/*
```

七项检查：能否加载、Judge 能否 import、墙钟算术、内存算术、outcome 四字段、
`statsTags` 覆盖、`view.js` 字段。细节见 `docs/出题指南.md` §五。

想真跑一局，有三条路：

| 工具 | 跑什么 | 需要什么 | 覆盖到哪 |
|---|---|---|---|
| `python tools/dev/renju_locally.py` | 真 Judge + 真玩家进程，假 Sandbox | 无 | 协议、规则、outcome 形状。约 1 秒 |
| `tests/judge_loader.py` + `unittest` | Judge 的纯函数 | 无 | 规则、方向、`_refine`。微秒级 |
| `python tools/probes/probe_renju.py` | 全链路 | WSL + unisolate + 真 Server | 真 cgroup、真墙钟、真清理 |

**`renju_locally.py` 只认识 `problems/gomoku`。** `PACK` 是写死的，没有参数；跑不了 reverse 包，也跑不了新题。想拿它试新题得改源码。

**`--check-pack` 是静态的**：它能发现「玩家墙钟比评测墙钟还长」这种矛盾，发现不了
「你写了 40 秒、实际一局要 80 秒」。后者只能跑十几局真对局看日志。

---

## 十、出题目前的几个已知坑

按「踩到的概率 × 后果」排。**下面这些都修过了**——写在这里是因为它们是出题时最容易
再犯的，不是待办清单。

| # | 坑 | 后果 | 现状 |
|---|---|---|---|
| 1 | Judge 的 outcome 缺 `reason` / `aTags` / `bTags` | 曾经让 match 永久卡死（§5.6） | **已修**：结算为失败评测，连续 3 次中止 match。`--check-pack` 提前发现 |
| 2 | Judge 的 `main()` 写了 `__main__` 守卫 | 曾经让单测起不来（§8.1） | **已修**：`judge_loader` 和 `--check-pack` 都改用 AST 替换调用 |
| 3 | 题面说可以 `import renju`，实际不行 | 玩家照做 → **被判违规冻结**（§8.2） | **已修**：`PLAYER_RESOURCES` 转发文件 + `-E -s` 替代 `-I`（`-E -S` 会连系统 site-packages 也关掉，numpy 导不进来） |
| 4 | 预算和 `LIMITS` 是两个手写数字（§5.1） | 算错了就是 `wall_killed` / `mem_killed` | **部分**：`--check-pack` 检查两者是否**矛盾**，不检查是否**合理** |
| 5 | Judge 的每方 `wallMs` 大于评测的 `wallMs` | 玩家卡死时外层先到，结果是 `wall_killed` 而不是「谁输了」 | **已修**：reverse 包从 60 秒改 30 秒；`--check-pack` 检查 |
| 6 | `endsAt` 写错就得改数据库 | L15 的直接后果 | 有意为之（§3.1） |
| 7 | 题包里放了二进制文件 | 曾经到派发时才 `UnicodeDecodeError` | **已修**：`load_pack` 在加载时试读每个文件 |
| 8 | `startsAt` 格式写错 | 加载时通过（只比字符串大小），之后「进行中/未开始」全错 | **未修**：不校验 ISO-8601 |

**第 5 条怎么修的值得看一眼**，因为它暴露的是「检查存在但指错了地方」：
`tests/test_renju_limits.py` 里有一条测试专门检查这个算术，但它**只测 `gomoku`**。
把同一个断言套到 `gomoku-reverse` 上当场失败，而没人想到去套。

```
reverse: 每方 wall 60000 + 上报开销 5000 = 65000ms，而评测总共 40000ms
```

修法有两层：reverse 包的 `wallMs` 改成 30 秒（仍是 CPU 上限的 6 倍），并且那条断言
现在**两个包都测**（`test_renju_reverse.py::TestResourceLimits`）。

---

## 十一、还没定的

| # | 问题 | 什么时候需要 |
|---|---|---|
| 1 | 题目目录里能不能有子目录 | 需要组织多文件时（要同时改判题机协议） |
| 2 | 是否需要「题目下线」的显式操作（而不是把目录移走） | 想删题时 |
| 3 | `problems` 表要不要 `available` 列来标记「磁盘上没了」 | 出现第一次不一致时 |
| 4 | 资源包要不要按用户区分（比如每人的初始代码不同） | 出现需要时 |
| 5 | ~~要不要一个 `--check-pack` 命令~~ → **已有**（`core/checkpack.py`，§九） | ✅ |
| 6 | Judge 的 outcome 契约要不要在**启动时**再验一次（不只是 `--check-pack`） | 有人跳过 `--check-pack` 直接上线时 |
| 7 | 玩家的多文件提交（现在只有 `main.py`） | 有人写出需要拆文件的解法时 |
| 8 | `startsAt` / `endsAt` 的格式校验（§十第 8 条） | 出现第一道时间判断错的题时 |