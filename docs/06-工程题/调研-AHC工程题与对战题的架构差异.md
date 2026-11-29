# 调研：AHC 工程题与对战题的架构差异

> 2026-11-28。问题：要给 Heurena 加一种**标准 AHC 式工程题**（单人提交 → 一个分数），
> 现有 `versus` 那套差多少。
>
> **标注**：**[实测]** = 这台机器上跑出来的；**[代码]** = 读代码读出来的，带 `file:line`；
> **[一手]** = AtCoder 官方页面或官方工具包，带 URL；**[推断]** = 从上面两类推的，没直接证据。
>
> **AHC 的一手材料是 2026-11-28 从 atcoder.jp 现抓的**（`curl`，问题页 + 官方工具 zip），
> 不是凭记忆。抓到的原始文件在 `/tmp/ahc-work/`（临时目录，会没）。
>
> **2026-11-28 从 `docs/02-提交格式与资源/` 移到这里。** 同时两处结论被修改：
> §四·Q5 末尾关于「`submissions` 复用哪条」的三选一**作废**，改为「工程题自己维护
> 一张提交表」（台账 X9）；新增 §2.8「提交物只有源码」，据此 `models` 留在 versus
> （台账 X10）。原因见同目录 `复盘-分层与状态归属.md` §四。本文其余部分未改。

---

## 一、结论

**`kind` 这道缝在「派发」这一层是够的，在「对局数据」这一层不够——但它本来就不该够，
文档里已经写死了这一点。**

具体分三层说：

1. **派发层（`records` / `/work` / 驱动）已经能跑单人题，不用改。** 这条是这次唯一
   **实测**过的结论：构造一个 `players = {"a": {...}}`、`maxPlayers: 1` 的载荷，
   驱动的 `validate.validate()` 原样接受，不报错（§五·Q6）。服务端那边
   `dispatch.api.work()` 也是把 `players` 原样透传、`maxPlayers = claimed.players`，
   没有一处假设「必须两个」（`dispatch/api.py:248-288`）。**题包格式文档 §2.4 说的
   「`records` 表本身和题型无关」是对的，代码也确实是这么写的。**

2. **「一局一个 record」这个假设渗到了三个地方，而且都不是 `kind` 管得着的。**
   - **时间预算公式**：`evaluationWallMs = 2 × wallMs + 5000`（`core/packs.py:359-372`）。
     这个 `2` 的理由写在 `packs.py:96-103`：「两个玩家并发」。单人题用这个公式只是多给
     一倍余量，**不致命**；但它同时意味着**「一个 record 里跑 100 个实例」不可行**——
     驱动会在 `2 × wallMs + 5s` 到点杀评测（`heurena-sandbox/evaluation.py:274-278`），
     而且服务端和驱动两头都校验这个不等式（`validate.py:158-170`）。想在一个 record 里
     跑完 100 个 2 秒的实例，要改的是**跨仓库的契约**，不是加个 `kind`。
   - **派发队列没有按题限流**：`records.claim` 是全局 FIFO
     （`dispatch/record.py:119-137`，`ORDER BY r.created_at, r.id`，不带 `problem_id`）。
     `max_running_per_problem` 这个闸门**只实现在 `versus` 里**
     （`config.py:14-24` 的注释、`versus/advance.py:144` 的 `_running_count`，`:167-173`），
     作用对象是 `matches` 表。新题型没有 `matches` 表，也就**完全没有闸门**：
     它建的 100 条 record 会立刻铺满所有判题机，把别的题饿死。
   - **「结束」的判定只有一个实现**：`core/api.py:206` 的 `_ended_by_track` 调
     `tracks_of`，而组装点传进去的是 `versus_api.is_ended`（`api/app.py:398,418`），
     它读 `rating_snapshots`（`versus/api.py:735-749`）。单人题没有快照，于是
     `endsAt` 过了以后题目页永远显示「进行中」。

3. **分数没有地方放，一处都没有。** 在 `server/src/heurena_server/**/*.sql` 里搜 `score`
   —— **零命中**；搜 `points` 只有一句注释（`versus/schema.sql:12`，说的是 `model_id`
   「points at」哪一行）[代码]。`versus_records.outcome` 是
   judge 的 JSON，`verdict` 是从它抽出来的**五值枚举**生成列，DB 层有 CHECK
   （`versus/schema.sql:131-148`）。AHC 的分数是**每个实例一个整数、提交级是求和或取最优**
   （§二），这个形状和「谁赢了」没有共同点。

**所以：加这个题型不是「给 `kind` 加一个值」，是「加一个和 `versus` 平级的包」。**
`kind` 管的恰好是「该找哪个包」——`dispatch/api.py:416-421` 和 `:463-465` 两个注册表，
加上 `packs.KNOWN_KINDS`（`core/packs.py:111`）和 `problems` 表的 CHECK
（`core/schema.sql:46`）各一处。这四处改完，「派发」这条线就通了，剩下的全在新包里。

**但在动手之前有一个决定必须先做：一个 record 装一个实例，还是一个 record 装一次提交。**
第 1 条说明前者今天就能跑；第 2 条说明后者要改跨仓库契约。**这一条决定其余所有工作量**
（§六·第 0 步）。

---

## 二、AHC 工程题的结构

### 2.1 题目页有固定骨架

AHC 的问题页（一手，日本语原文；英文版同页后半）按固定小标题组织：

```
問題文      故事 + 输出什么
得点        分数怎么算
入力        输入格式 + 约束
出力        输出格式
入力生成方法  gen 的算法（用 rand(L,U) 这种伪代码写）
テストケース数 暂定多少个、系统测试多少个、seeds.txt 的哈希
ツール       输入生成器 / 本地评测器 / 可视化器 的下载链接
```

出处举例：<https://atcoder.jp/contests/ahc001/tasks/ahc001_a>、
<https://atcoder.jp/contests/ahc030/tasks/ahc030_a>、
<https://atcoder.jp/contests/ahc050/tasks/ahc050_a>。

**「入力生成方法」是一段可执行的规格，不是描述。** ahc001 写的是 `rand_chacha::ChaCha20Rng`
的 `seed_from_u64`，官方工具包里的 `gen.rs` 就是这段规格的实现，逐字节对应
（<https://img.atcoder.jp/ahc001/ded8fd3366b4ff0b0d7d053f553cdb84.zip>，
`tools/src/bin/gen.rs:9-11`）。

### 2.2 一个提交 = 若干个实例，每实例一个分数，求和

| 比赛 | 暂定 | 系统 | 提交级分数 | 出处 |
|---|---|---|---|---|
| ahc001 | 50 | 1000 | 各例得分之和 | `ahc001_a` |
| ahc002 | 100 | 无（不办系统测试） | 各例得分之和 | `ahc002_a` |
| ahc003 | 100 | 3000 | 各例得分之和 | `ahc003_a` |
| ahc008 | 100 | 2000 | 各例得分之和 | `ahc008_a` |
| ahc030 | 50 | 3000 | **相对分**之和 | `ahc030_a` |
| ahc050 | 150 | 无 | 各例得分之和 | `ahc050_a` |
| ahc060 / 065 / 070 | 150 | 无（不办系统测试） | 各例得分之和 | `ahc060_a` 等 |

**「100 个实例」不是常数。** 早期几场是 100（ahc002/003/004/005），ahc001 是 50/1000，
2025 年之后的几场是 **150 且不办系统测试**（ahc050 是 2025-07-06、ahc060 是 2026-02-01、
ahc070 是 2026-08-29，都写「コンテスト終了後のシステムテストは行われない」）。
**不要把它写死成 100。**

**相对分**出现在一部分比赛里，公式照抄原文：

> ahc030：`round(10^9 × 全参加者中の最小絶対スコア / 自身の絶対スコア)`
> ahc018：`round(10^9 × 全参加者中の最小消費体力 / 自身の消費体力)`

相对分有一个对战题完全没有的性质：**一个提交的分数依赖其他所有人的提交**。所以它是
赛后算的，而且每次有新提交榜都会重算（`ahc030_a`「About relative evaluation system」段）。
**绝对分**（ahc001/002/050 等）则是提交自己的性质，可以就地算完。

### 2.3 出错了怎么办：两套规则，按测试阶段分

原文（`ahc001_a`）：

> 各テストケースの得点の合計が提出の得点となる。
> 暫定テストでは、一つ以上のテストケースで不正な出力や制限時間超過をした場合、提出全体の判定がWAやTLEとなる。
> システムテストでは、不正な出力や制限時間超過をした場合、そのテストケースのみ0点となる。

翻译成平台语言：**暂定测试里任何一例炸 → 整个提交 0 分；系统测试里炸一例 → 只扣那一例。**
ahc030 更进一步：暂定和系统都是「那一例 0 分，并从 MIN 的计算里剔除」
（`ahc030_a`「Scoring」段）。

**注意这和 Heurena 台账 E4 不一样。** E4 写的是「任一 case 非 AC → 整次提交总分 0」
（`docs/决议台账.md:61`），那是照抄了**旧 AHC 的暂定测试**规则。2023 年以后的比赛
基本都改成按例扣分了。E4 现在是 🟡「单次运行题专用，第一版不适用」，真做的时候要重新定。

### 2.4 时间限制：一个数，不是两个

**这一条要纠正任务描述里的一个前提。** 官方规则页原文（<https://atcoder.jp/contests/ahc050/rules>）：

> 実行時間は実時間とCPU時間の大きい方で計測されます。並列化は禁止されていませんが、
> 実行時間を短くすることには繋がりません。

即 **`max(墙钟, CPU)`**，每例一个 `Time Limit`。问题页上写的是
`Time Limit: 2 sec / Memory Limit: 1024 MiB`（ahc050）、`5 sec`（ahc001）。
**没有「2 秒 CPU / 4 秒墙钟」这种双限。** 那句「并行不禁止但没好处」也说明这是**单核**
的计时模型——和 Heurena 按 cgroup 累计 CPU 扣账（`docs/02-提交格式与资源/评估-资源档位提交.md` §H4）
是同一个思路，但 AHC 取的是 max 而不是纯 CPU。

### 2.5 官方工具包里到底有什么

我下了三份（ahc001 / ahc030 / ahc050），结构一致：

```
tools/
├── Cargo.toml
├── seeds.txt            50 个 u64，一行一个
├── in/0000.txt … 0049.txt   已按 seeds 生成好的输入
└── src/
    ├── lib.rs           Input 结构、parse_input、compute_score（ahc030）
    └── bin/
        ├── gen.rs       stdin 读 seeds.txt … 不，读 argv 给的 seeds 文件
        ├── vis.rs       读 in + out，算分，写 svg/html
        └── tester.rs    只有交互题有（ahc030）；起子进程，边喂边读，最后打印分
```

**`gen.rs` 的调用方式**（ahc030，`tools/README.md:27`）：
`cargo run -r --bin gen seeds.txt` → 输出到 `in/{:04}.txt`。

**`tester.rs` 的分数去向**（`tools/src/bin/tester.rs:24`）：`eprintln!("Score = {}", score)`，
**标准错误**。`vis.rs` 打到标准输出（`vis.rs:28-30`）。

### 2.6 榜单与 rating

- 比赛页显示 `Rated Range: All`（<https://atcoder.jp/contests/ahc050?lang=en>，
  ahc001 同）——**AHC 是有 rating 的**。
- 选手历史页有 `Performance` / `New Rating` / `Diff` 三列
  （<https://atcoder.jp/users/tourist/history?contestType=heuristic>，
  ahc028 那行：`Performance 2471` → `New Rating 2382` → `+83`）。
- **这个 rating 是「一场比赛一个数」，从最终名次算出来的**，不是逐局 Elo。
  它和 `versus` 的 `ratings` 表在粒度上根本不是一回事。
- 并列同分同名次：`ahc050_a`「同じ得点を複数の参加者が得た場合、提出時刻に関わらず同じ順位となる」。
  早期（ahc004/005）是「先达到该分数的排前面」，规则改过。

### 2.7 我**没有**找到的东西

任务描述里提到 `score.txt` / `result.json` 的约定。**三份官方工具包里都没有这两个名字**
（在解压出来的源码和 README 里全文搜索，零命中）。官方工具只在**本地**算分并打到
stderr/stdout，**没有任何文件落盘约定**。在线判题器内部怎么存分，不公开。

**所以：不要照搬一个不存在的 `result.json` 格式。** 平台和 judge 之间的返回形状是
**我们要定的**，AHC 没有给答案（§六·第 3 步）。

### 2.8 提交物只有源码，没有第二个文件的位置

> 2026-11-28 补。来自同一批抓下来的 ahc050 规则页（`/tmp/ahc-work/rules.txt`）。

| 查什么 | 结果 |
|---|---|
| 规则页的「言語」一节 | 语言表每行是 `Language / Compile / Interpreter / Execution Command`，**每条命令都只对一个源文件操作**（`Main.fish`、`Main.cbl`、`Main.lisp`、`Main.sd7`、`Main.wat`……） |
| 规则页搜 `ソースコード` / `バイナリ` / `ファイルサイズ` / `サイズ` | **全部零命中** |
| 题目页「ツール」节出现的「コンパイル済みバイナリ」 | 那是**可视化器的预编译版本**，不是提交通道 |

**这是负面证据，不是明文禁止。** AHC 没有说「不许传二进制」，是整套提交流程
**没有任何位置**能放下第二个文件。

对我们的后果：**工程题不需要 `model.bin`**，提交就是「源码 + 语言」。这与
versus 不同，versus 的 `models` 表因此留在 versus（台账 X10）。
如果将来真要做携带数据文件的工程题，那是**偏离 AHC 的独立产品决定**，要单独论证。

---

## 三、我们的 `versus` 架构假设了什么

### 3.1 一处定义、三处引用

| # | 假设 | 位置 |
|---|---|---|
| A1 | 一次评测有两个参与方，标签是 `a` / `b` | `core/packs.py:39`（`RESERVED_STEMS`）、`dispatch/api.py:309`、`half` 的 `("a","b")` 字面量散在十几处 |
| A2 | 一次评测 = 一局 | `versus/advance.py:288-302`（`_start_one` 建一条 record）、`versus/schema.sql:118-148` |
| A3 | 一局的结果是五个值之一 | `versus/rules/outcomes.py:19`、`versus/schema.sql:146-147`、`versus/settle.py:92-98` |
| A4 | 结果要 `reason` + `aTags` + `bTags` | `versus/rules/outcomes.py:88-104` |
| A5 | 一个结果改变两个人的 rating | `versus/settle.py:170-186`（`_score`） |
| A6 | 违规 → 冻结提交 + 中止 match | `versus/settle.py:189-239`（`_void`） |
| A7 | 「有没有结束」看 `rating_snapshots` | `versus/api.py:735-749`、`api/app.py:398,418` |
| A8 | 一个 record 的时长 = `2 × wallMs + 5s` | `core/packs.py:359-372` |
| A9 | 派发是全局 FIFO，没有按题限流 | `dispatch/record.py:119-137` |
| A10 | 提交是「一人一题一赛道一份出战代码」 | `versus/schema.sql:34-66`（`is_active` + 偏唯一索引 `:65-66`）、`versus/store.py:73-77`（提交时把旧的 `is_active=0`） |
| A11 | judge 收到的 `players` 至少一个，最多两个 | `heurena-sandbox/validate.py:143-149,257-269` |

### 3.2 拆表这件事文档早就想到了

`docs/server-数据模型.md:382`：

> `versus_records` 的字段只在对战题里有意义。以后加单次运行题，它有自己的
> `scored_records`（`submission_id`、`score`、`cases_passed`……），不会被迫继承一堆
> `player_b = NULL`。

`docs/server-题包格式.md:139`：

> 所以 `versus_records` / `matches` / `ratings` 这三张表是「对战题」的表。加一种非对战
> 类型时，不能指望复用它们——它有自己的子表。`problems.kind` 就是那道分界线。

**这部分设计是对的，代码也是照它做的。** 问题不在 `versus` 的表形状，在**表外面那三处
没被 `kind` 管住的假设**（A7、A8、A9），以及 `submissions` 这张表住在 `versus` 里（A10）。

### 3.3 `kind` 已经在哪些地方真的被读了

全文搜索 `kind`（`server/src/heurena_server/**/*.py`），真正**分支**的只有五处：

| 位置 | 干什么 |
|---|---|
| `core/packs.py:235` | 加载时拒绝未知值（`KNOWN_KINDS`） |
| `core/schema.sql:46` | DB 层 CHECK |
| `dispatch/api.py:416-421` | 选 handler |
| `dispatch/api.py:463-465` | 选 advancer（可缺） |
| `core/api.py:133,168` | **原样返回给客户端**，平台自己不用 |

另外 `api/app.py:64-65` 是注册表本身。**前端从来没读过它**：`web/src` 里搜 `kind`
**零命中**，`'versus'` 也零命中（只有两处注释提到 `versus/` 的路径），
`ProblemSummary` 类型里也没有这个字段
（`web/src/api/types.ts:12-20`）。所以 L55 说的「前端按它决定渲染哪套界面」
（`docs/决议台账.md:177`）**还没实现**——新类型上线时，前端会把单人题渲染成对战题页面。

---

## 四、逐项差异

### Q1 没有对手

**AHC：** 一次提交一个程序，一套输入，一个分数。没有第二个参与方。

**Heurena 今天：** `records.files` 是自由映射（`dispatch/schema.sql:16` 的 `files TEXT NOT NULL`，
注释写「JSON: {filename: source code}」），内容由题型决定，dispatch 只透传
（`dispatch/record.py:8-10` 的模块 docstring 明说）。
生产路径上的唯一解析器是 `versus/api.py:459` 的 `resolve_files`，它认
`player_<a|b>.<后缀>`，别的名字**跳过**（`:510-524`）。

**单人记录长什么样：** `{"player_a.py": {"submissionId": 42}}`。

**[实测]** 在内存库上跑 `resolve_files`：

```
resolve_files, one side : {'a': {'source': 'print(1)', 'language': 'python', 'modelId': None}}
_literal_players, one   : {'a': {'source': 'print(1)', 'language': 'python', 'modelId': None}}
```

**`work()` 处理得了**：`players` 原样进载荷（`dispatch/api.py:284`），
`maxPlayers` 取 `claimed.players`（`:288`），没有任何地方断言长度是 2。

**要改的：**

| 改动 | 大小 |
|---|---|
| 新题型自己建 record 时写 `{"player_a.py": {"submissionId": ...}}` | 免费（复用现有解析器） |
| 或者给 `work()` 加「按 kind 选解析器」——今天只有一个 `resolve_files` 参数（`api/app.py:824`），第二个题型要么复用它，要么这里要加一层 | 小（约 20 行 + 测试） |
| `packs.RESERVED_STEMS` 目前只挡 `player_a` / `player_b`；单人题复用 `player_a` 就不用改 | 免费 |

**结论：这一条是通的。** 名字叫 `player_a` 有点别扭，是唯一代价。

---

### Q2 分数不是胜负

**AHC：** 每例一个整数（`round(10^6 × …)` 之类），提交级是求和或取相对分之和。

**Heurena 今天：**

- 结果必须是五个字符串之一（`versus/rules/outcomes.py:19`），
  `parse_outcome` 还会查 `reason` 非空、`aTags`/`bTags` 是数组（`:88-104`）；
- DB 有 CHECK（`versus/schema.sql:146-147`）；
- **全仓 `.sql` 里没有任何 `score` 列**（搜 `score` 零命中）[代码]；
- `settle.py:92-98` 的 `OUTCOME_WORDS` 把五个值映射成 `win/loss/draw/violation/no_contest`
  写进 `submission_stats`。

**要改的：** 新题型要有自己的 outcome 形状和解析器。建议：

```json
{"score": 1234567, "reason": "ok", "tags": ["solved_all"]}
```

- `score` 是整数、可为负？AHC 里可以是 0，也可能有负分（不是所有题），**自己定死**；
- `reason` 保留，因为它是唯一能跨题统计的东西（L60 的理由，`outcomes.py:58-65`）；
- `tags` 只要一份，不要 `aTags`/`bTags`——没有 a 和 b。

**大小：中。** 一个新包里的一个解析函数 + 一张带 CHECK 的子表。**`kind` 的 handler 缝在这里是够的**，
因为 `dispatch/api.py:419` 就是按 kind 查表。

**但 `--check-pack` 会假报错。** `core/checkpack.py:52` 把四个字段写成字面量：

```python
OUTCOME_FIELDS = ("result", "reason", "aTags", "bTags")
```

它注释里说「不 import `versus` 的规则是为了让这个工具能检查还没有 handler 的 kind」
（`checkpack.py:47-51`），**但字段表本身还是 versus 的**。任何单人题的 judge 都会被
`_check_outcome_contract`（`:397-436`）判错。可选方案：改成按 kind 查表，或者把这段检查
改成题型自己提供。**这是 `kind` 的一道真漏。**

---

### Q3 一次提交多个实例

**这是最大的一条。** 三个独立的问题：

#### (a) 一局 = 一条 record

`versus/advance.py:288-302`：每局建一条 record，`files` 里两个提交 id，`players=2`。
没有「一批」这个概念。

#### (b) 队列没有按题限流

`dispatch/record.py:119-137` 的 claim：

```sql
WHERE id = (
  SELECT r.id FROM records r
   WHERE r.state = 'created'
     AND NOT EXISTS (... refusals ...)
   ORDER BY r.created_at, r.id
   LIMIT 1)
```

**不带 `problem_id`，也不带任何配额。** 所有记录平权，先到先发。

`max_running_per_problem` 这个名字有误导性：它**只在 versus 里被解释**，
数是 `matches` 表里 `status='running'` 的行（`versus/advance.py:144`、`:167-173`），
单位是「比赛」不是「评测」。`config.py:16-25` 的注释写得很清楚：per (problem, track)。
dispatch 只是把 `gate` 这个整数原样转交（`dispatch/api.py:77-82`、`:465`），
**它自己不算任何东西**（`server-模块划分.md` 说「`gate` 是一个标量，不是 `Config`」）。

**后果：** 单人题如果一次建 100 条 record，这 100 条会立刻被所有判题机抢走，
把其它题挤到队尾。AHC 一场 150 例 × 若干选手同时跑，这个池子会被一个题占满。

#### (c) 两种装法，代价差一个数量级

| 方案 | 一条 record 装什么 | 能不能今天跑 | 代价 |
|---|---|---|---|
| **A. 一个实例一条 record** | 一个程序 × 一份输入 | ✅ 能（`/work` 一次一个 record） | 要自己的闸门、自己的失败重试、自己的聚合 |
| **B. 一次提交一条 record** | 一个程序 × 100 份输入，judge 内部循环 | ❌ 不能 | 要改 `evaluationWallMs` 公式（跨仓库）、要加 `instances` 字段、要驱动允许 judge 复用或重建玩家进程 |

**方案 B 被三件事挡住，都是硬的：**

1. **时间**：`evaluationWallMs = 2 × wallMs + 5000`（`core/packs.py:359-372`），
   驱动在 `_serve` 里拿它当 select 超时（`heurena-sandbox/evaluation.py:274-278`），
   judge 自己的 box 也是这个墙钟（`evaluation.py:241-242`）。100 个 2 秒实例 = 200 秒，
   公式给的 9 秒。**不换公式不可能。**
2. **进程**：驱动的 `spawn` 拒绝重名 side（`handlers.py:236-237`），
   而 `kill` **不从 `_handles` 里删**（`handlers.py:401-407`，只调 `handle.kill()`）。
   所以 judge 跑完第 1 例、`kill` 掉、再 `spawn("a")` → `bad_request: player 'a' already exists`。
   想复用得靠驱动加一个「释放 side」的 op；`handlers.release_box`（`:193`）存在但**没有暴露成 RPC**
   （`rpc_client.py:44` 的 `ALL_OPS` 只有六个）。
3. **EOF**：RPC 词汇里**没有关闭 stdin 的 op**。`player.py:108` 有 `close_stdin`，
   但只有 `wait()`（`:167`）和 `close()` 调它。一个「读到 EOF 就输出答案」的批处理程序
   在 judge 不调 `wait` 的情况下**永远等不到 EOF**，只能撞墙钟。

**所以：方案 A 是唯一今天能落地的，也是唯一不碰跨仓库契约的。**

方案 A 的新问题是：100 条 record 谁来管？需要一个「作业」概念——
一次提交 → 一个 job → N 条 record → 聚合分数。这张 job 表就是 `docs/server-数据模型.md:382`
说的那个 `scored_records` 的近亲，粒度比它粗一层。

**大小：大。** 新包（schema + advance + settle + api + store），加上下面 Q4/Q5 的闸门和聚合。

---

### Q4 输入生成

**AHC：** 一个种子 → 一份输入。官方 `gen.rs` 从 `seeds.txt` 读 u64，
`ChaCha20Rng::seed_from_u64`，写 `in/{:04}.txt`。种子赛后公开，所以**输入可复现**。

**Heurena 的 `records.seed` 是不是同一个东西：是，而且比 AHC 的还方便一点。**

- 它就在 `records` 表里，和题型无关（`dispatch/schema.sql:14`），
  `docs/server-数据模型.md:393-395` 明说「单次运行题要随机 seed 生成测试输入」；
- 建局时生成（`versus/advance.py:291`，`secrets.token_hex(16)`）；
- 每次派发都带同一个值，重派不变（`dispatch/api.py:264-272`）；
- 通过 `heurena.json` 放进 `judge.files`（`api.py:272`），judge 用 `open("heurena.json")` 读
  （`problems/gomoku/judge.py:552`）。

**方案 A 下，每条 record 各有一个 seed**，所以 100 个实例天然有 100 个独立种子，
不需要「从一个主种子派生 100 个」那套。

> ⚠️ **2026-11-28 更正：这一段是错的。** 「每 record 一个随机 seed」在工程题里是
> **bug 不是特性**：那意味着每份提交跑的是不同实例，分数根本不可比。已改为
> 「种子全员固定，写进 `meta.json` 的 `seeds`」（台账 X14）。方案 A 本身仍然成立，
> 但它的好处理由不是这一条。

**生成器放哪：题包里，judge 里调。**

- **能到 judge 吗：能，但必须写进 `resources`。**
  这里有一处**文档与代码不一致**：`docs/server-题包格式.md:268` 说「题目目录里的文件全部下发」，
  而代码 `core/packs.py:186-212`（`judge_files`）只发 `judge_path` + `resources`。
  **以代码为准**：不写进 `resources` 的生成器到不了 judge。
- **也会到玩家手里**：`dispatch/api.py:257` 把同一份 `resources` 名给每个 player，
  驱动复制进玩家目录（`heurena-sandbox/handlers.py:475-477`）。
  **对 AHC 这是对的**——选手本来就该拿到 gen 和样例输入。**但种子不进玩家目录**
  （只有 `judge.files` 里有 `heurena.json`），所以选手有生成器没种子。这个分割正合适。
- **约束**：题包里的文件必须是 UTF-8 文本（`packs.py:375-408`，加载时逐字节试读），
  `judge.files` 总大小 ≤ 4 MiB（`heurena-sandbox/config.py:215`）。
  `gen.rs` 这种几十行的文件毫无压力；**但如果想把 ahc001 那 2 MB 的 `in/` 预生成输入也塞进题包，
  就顶到 4 MiB 的边了，而且每次派发都重传一遍**——不建议。

**大小：小。** 平台侧零改动，只要新题包把生成器声明在 `resources` 里。
需要写进新题型的出题指南：**「生成器必须进 `resources`，且必须能从 `heurena.json` 的 seed 复现」**。

**真正的坑是复现性，不是生成器。** 重派时 seed 不变（好），但**如果一次提交被重新评测**
（重跑、改题后重算），`records.seed` 是建 record 那一刻生成的——只要不重建 record 就不变。
所以方案 A 要保证「重跑 = 重新 dispatch 同一条 record」，而不是「删了重建」。
现有的 `reclaim_expired`（`dispatch/record.py:176-187`）和 `invalidate_all_on_restart`（`:190-200`）
都是「清 key、回 created」，**seed 不动**，符合要求。

---

### Q5 rating / 天梯

**AHC：** 有 rating，但是**一场比赛一个数**，从最终名次算（§2.6）。没有「逐局 Elo」。
榜单就是「按提交级分数降序」。

**Heurena 今天：** 三张表全是 versus 形状：

| 表 | 一行是什么 | 为什么单人题不能用 |
|---|---|---|
| `ratings` | (user, problem, track) → Elo 分 | 单人题不两两对局，没有 Elo 的输入 |
| `matches` | 一次「打 10 局」的申请 | 单人题没有「和谁打」这件事（`docs/server-数据模型.md:311` 原话） |
| `rating_snapshots` | 赛道结束时冻的榜 | 形状跟着 `ratings` 走 |
| `submission_stats` | (submission, tag) → 次数 | 可以借鉴形状，但词表是 `win/loss/draw/...`（`versus/settle.py:92-98`） |

**单人题要的是：** 一张榜，`SELECT user_id, MAX(total_score) GROUP BY user_id ORDER BY 2 DESC`，
加上 `submitted_at` 做并列时的次序（或者按 AHC 的做法：并列同名次）。

**`kind` 要管什么：** 就管「这个题有没有天梯、天梯长什么样」——而它今天管不了，
因为**「结束」的判定是硬连到 `rating_snapshots` 的**（A7）：

```
core/api.py:206   bool(tracks_of(cur, problem_id, track["id"])) if tracks_of else False
api/app.py:398    tracks_of=versus_api.is_ended
api/app.py:418    tracks_of=versus_api.is_ended
```

`versus_api.is_ended` 读 `rating_snapshots`（`versus/api.py:735-749`）。
单人题永远不会有那一行，于是 `endsAt` 过了还是 `ongoing`。

**要改的：** 组装点按 kind 选 `ended` 谓词。最小改法是把 `tracks_of` 换成一个
`(kind, cur, problem_id, track) -> bool` 的注册表，和 `HANDLERS` / `ADVANCERS` 并列。
`core` 不用知道任何 kind（保持 `server-模块划分.md` §五 的规则）。

**大小：中。** 一个新榜的查询 + 一个按 kind 的谓词注册表 + `api/app.py` 两处调用点。

**顺带一条：`submissions` 住在 `versus` 里**（`versus/schema.sql:34`），而且带
`is_active`（一人一份出战代码）和 `frozen_at`（违规冻结）两个纯对战语义的列
（`docs/server-数据模型.md:145-148` 自己承认）。单人题如果「可以交很多份、各自评分」，
这两列都不合适。

> ⚠️ **本节结论已作废（2026-11-28）。** 原文给了三个选法（复用 / 永远 `is_active=1` /
> 自己一张），推荐了「永远 `is_active=1`」。**改为「工程题自己一张表」**（台账 X9）：
> 「出战代码」这个概念工程题没有，把它留成恒为 1 的列不是省钱，是把一个错误的概念
> 固化进 schema。详见同目录 `复盘-分层与状态归属.md` §四。

---

### Q6 judge 接口只有 side，一个 side 行不行

**契约原文**（`docs/01-沙箱与执行层/契约-work载荷与judge接口.md:59`）：

> `players.<side>` | 键必须 ⊆ `{"a","b"}` 且非空 | 驱动

**驱动实现**（`validate.py:143-149,257-269`）：

```python
if max_players > len(config.PLAYER_SIDES): ...      # ≤ 2
if len(players) > max_players: ...                  # 不能多于 maxPlayers
unknown = set(obj) - set(config.PLAYER_SIDES)       # ⊆ {a,b}
if not isinstance(obj, dict) or not obj: ...        # 非空
```

**没有「必须两个」。** **[实测]** 用 `validate.validate()` 直接验：

```
ACCEPTED one side: ['a'] max_players = 1
promised MB = 320
side_ok('b') = True
ACCEPTED two sides: ['a', 'b']
REJECTED zero sides: players is missing, empty, or not an object
REJECTED two sides with maxPlayers=1: players names 2 sides but maxPlayers is 1
```

（`promised MB = 320` = `playerMemMb 256 × 1 + judgeMemMb 64`，
`supervisor._promised_mb`，`supervisor.py:344`——**单人题自动只预留一份内存，不用改。**）

**`spawn(side)` 也只认载荷里有的 side**（`handlers.py:229-236`），
一个 side 的载荷就只允许 spawn 那一个。judge 写 `box.spawn("a")` 就够。

**所以：「一个 side」是合法输入，今天就能跑。**

**真正卡住的是「一个评测里跑多个实例」**（§四·Q3(c)）：`kill` 不释放 side、
`spawn` 拒绝重名、没有关闭 stdin 的 op。**这三条都不影响方案 A**，因为方案 A 一条 record
只跑一个实例、一个进程、一次退出。

**大小：零（方案 A）。** 如果将来要走方案 B，驱动要加一个 `release(side)` 或 `close_stdin(side)`
的 op —— **中，且是跨仓库的**（`rpc_client.ALL_OPS` 要加，`handlers.table()` 要加，
`协议设计.md` §7.2 要加一行）。

---

### Q7 顺带发现的两条：AHC 有、我们对战题都没有的东西

不在任务清单里，但会影响「标准 AHC 工程题」这个说法到底要复刻多少：

| # | AHC 有 | Heurena 今天 | 要不要 |
|---|---|---|---|
| G-a | **可视化器**：官方给 `vis.rs`，读 in+out 画 SVG/HTML，赛后公开 | 题包自己写 `view.js`（L57），平台只转发 `outcome.data` | 单人题多半需要（棋盘类没有图看不懂）；用现有 `view.js` 机制即可，**零平台改动** |
| G-b | **本地评测器** `tester.rs`：起选手进程、喂输入、算分 | 没有；`renju_locally.py` 只认 gomoku（`docs/server-题包格式.md:606`） | 出题体验问题，不是平台功能。可以先不做 |

---

## 五、`kind` 这道缝够不够

### 够的部分（不用改）

| 能力 | 为什么够 |
|---|---|
| 派发一条单人评测 | `records.files` 是自由映射；`players` 一个 side 合法 [实测] |
| 按题型选结算逻辑 | `HANDLERS` 注册表（`dispatch/api.py:419`） |
| 按题型选推进逻辑 | `ADVANCERS` 注册表，**可缺**（`dispatch/api.py:42-48` 的注释明确写了「单次提交打分的题型就是」这种情况） |
| 题包校验 | `packs.load_pack` 只有一个 `kind` 分支（`packs.py:235`） |
| 前端渲染 | 有 `view.js` 机制（L57），虽然现在只用于对局回放 |
| 内存预留 | 驱动按 `len(players)` 算（`supervisor.py:344`），单人题自动对 |

### 漏的部分（必须动，而且不都在 `kind` 名义下）

| # | 漏在哪 | 具体 | 大小 |
|---|---|---|---|
| **L1** | `packs.KNOWN_KINDS`（`core/packs.py:111`）+ `problems` 表 CHECK（`core/schema.sql:46`） | 加一个值。**CHECK 不能 ALTER**，要重建 `problems` 表（migration 012）。v2 的 `002_tracks.sql` 是现成模板（重建 + `PRAGMA foreign_key_check`） | **中**（一个迁移，约 40 行，但 `problems` 被 5 张表引用，要小心） |
| **L2** | `core/checkpack.py:52` `OUTCOME_FIELDS` + `:437-470` `_check_tags` | 两处写死了 versus 的四字段和 `_tags(result, black)` 五值签名。单人题的包会被**假报错** | **小**（改成按 kind 查表，或让题型提供检查函数） |
| **L3** | `core/api.py:206` + `api/app.py:398,418` | 「结束」只有一个实现（`versus_api.is_ended`，读 `rating_snapshots`）。单人题永远不结束 | **小–中**（加一个按 kind 的谓词注册表） |
| **L4** | `dispatch/record.py:119-137` | claim 是全局 FIFO，没有按题配额。单人题的 N 条 record 会饿死别的题 | **中**（要么 dispatch 加按题配额，要么新题型自己把并发压到 1 条） |
| **L5** | `core/problems.py:29,88` | 内存预留硬编码 `MAX_PLAYERS = 2`：`playerMemMb × 2 + judgeMemMb`。单人题多算一倍 | **小**（今天这个列**没人读**，`:83-86` 自己说 admission 还没实现，所以是化妆问题；真要改就改成按 `kind` 取） |
| **L6** | `web/src/api/types.ts` / `Problem.tsx` | 前端完全不读 `kind`（`web/src` 搜 `kind` 零命中）。单人题会渲染成对战页（「开始匹配」按钮、天梯表），点下去 404 | **中**（L55 本来就要做，不是这次新增的债） |
| **L7** | `versus/schema.sql:34`（`submissions` 的归属） | 见 Q5 末尾。三选一，选 (ii) 就只需文档说明 | **小**（选 ii） |

### 一句话

**`kind` 这道缝在「派发」上够用、在「题包校验」和「结束判定」上漏了两处、在「队列公平」
上根本没覆盖。** 前两处是几十行的事；第三处是这次真正的工作量所在，而它跟 `kind` 无关，
是 `records` 这张表从来没有过「按题限流」。

---

## 六、实现建议

### 第 0 步：先定一件事，再写一行代码

**一个 record 装一个实例，还是一个 record 装一次提交？**

- **选 A（一个实例一条 record）**：今天就能跑通，代价是 N 条 record 的编排和限流要自己做。
- **选 B（一次提交一条 record）**：要改 `evaluationWallMs` 公式（服务端 + 驱动两头校验，
  `packs.py:359-372` / `validate.py:158-170`）、加 `instances` 字段、驱动加 op。**跨仓库。**

**建议 A。** 理由不是「A 简单」，是 A 的每一条约束都已经在代码里成立（seed 每条 record 一个、
失败重试按 record、内存按 record 预留），而 B 要同时推翻这三条。B 也不是不能做，
但它应该在 A 跑过一段时间、知道「100 条 record 的编排到底疼不疼」之后再评估。

**这一步要用户拍板，不是 AI 拍板。**

### 第 1 步：让 `kind` 认识新值（L1 + L2）

1. `core/packs.py:111` 加 `"single"`（名字待定）；
2. `core/schema.sql:46` 的 CHECK 加值 → 需要 `migrations/012_*.sql` 重建 `problems` 表。
   照 `002_tracks.sql` 的写法。**好消息：关外键和查孤儿这两件事 `migrations/__init__.py`
   已经统一做了**（`:74` `PRAGMA foreign_keys=OFF`、`:91` `PRAGMA foreign_key_check`、`:100` 打开），
   迁移脚本里只要写 `CREATE new / INSERT SELECT / DROP old / RENAME`。
   **`problems` 被 `records`、`submissions`、`matches`、`ratings`、`rating_snapshots` 五张表引用**，
   重建后要逐表确认外键还指得对。
3. `core/checkpack.py` 的 `OUTCOME_FIELDS` 和 `_check_tags` 改成按 kind 查表。
   最省的做法：两个注册表 `OUTCOME_FIELDS[kind]` 和 `TAG_CHECK[kind]`，
   缺省行为保持现状（unknown kind 不做这两项检查）。

**验收：** `--check-pack` 对两个五子棋包的结果**一字不变**；对一个最小的单人包不报假错。

### 第 2 步：新包 `server/src/heurena_server/single/`

对照 `versus/` 的五个文件，但去掉所有对战概念：

| 文件 | 内容 | 大致规模 |
|---|---|---|
| `schema.sql` | `single_jobs`（一次提交一行：submission_id、状态、total_score、实例数、结束时间）+ `single_records`（record_id PK、job_id、instance_index、score、outcome、verdict） | 60–100 行 |
| `rules/outcome.py` | `parse_outcome({"score": int, "reason": str, "tags": [...]})` | 40 行 |
| `settle.py` | 存 outcome、写 score、可能记 tags | 60 行 |
| `advance.py` | 建 job、按实例建 record、全部完成时算总分、失败重试、连续失败中止 | 150–200 行 |
| `api.py` | 提交（复用 `versus.store.submit` 还是自己一份，见 Q5）、我的分数、榜单、单次提交详情 | 150 行 |

**不要做的：** 不要复用 `ratings` / `matches` / `rating_snapshots`。
`docs/server-数据模型.md:382` 已经说清楚为什么。

### 第 3 步：定 judge 的返回契约，写进题包格式文档

AHC 没有公开的 `result.json`（§2.7），**这个形状要我们自己定**。建议：

```json
{"score": 1234567, "reason": "ok", "tags": ["all_placed"]}
```

必须回答的问题（写进文档，别留给实现者猜）：
- `score` 允许负数吗？
- 一例失败（TLE / 崩溃 / 输出非法）怎么表示——judge 返回 `score: 0`，还是平台判它没结果？
  **AHC 的答案是「那一例 0 分，其它照算」（系统测试口径）**，但对战题的 `*_violation`
  会冻结提交（`versus/settle.py:189-239`）。单人题**不应该冻结**——一个坏实例不等于坏程序。
- 总分是 `SUM` 还是 `MAX` 还是别的？（AHC 是 `SUM`。）

### 第 4 步：限流（L4）

三选一，按代价排：

1. **最省**：新题型**同时只放 1 条 record 进池子**，前一条结算完再建下一条。
   这样 claim 的全局 FIFO 不被灌满，也不需要改 `dispatch`。
   代价：一个选手的 100 例是串行的，墙钟变成 100 × 单例时间。
2. **中**：`dispatch/record.py` 的 claim 加一个「每 (problem) 最多 N 条在飞」的条件。
   要注意这会让 `claim` 的 SQL 变复杂，而它是全平台最热的一条语句。
3. **重**：dispatch 里加一个真正的 admission（`problems.total_memory_mb` 那个列现在空着，
   `core/problems.py:83-86` 说 admission 还没实现）。

**建议先做 1，它让第 2 步的代码先跑起来，再决定要不要 2。**

### 第 5 步：结束判定（L3）

`api/app.py:398,418` 现在是写死的 `versus_api.is_ended`。改成和 `HANDLERS` 并列的注册表：

```python
ENDED = {"versus": versus_api.is_ended, "single": single_api.is_ended}
```

`core/api.py` 不用动——它已经收一个 `tracks_of` 回调了（`:206`），只要组装点按 kind 挑一个。

### 第 6 步：出题指南 + 一个真包

- 新写一份 `docs/出题指南` 的单人题章节：生成器进 `resources`、从 `heurena.json` 读 seed、
  score 契约、一例失败怎么办；
- 写一个最小的单人包（比如「给 N 个点，求最短路径」之类），跑通 `--check-pack` + 真判题机；
- **这一步之前不要动前端。** 前端读 `kind` 是 L55 的债，单独一批做。

### 规模估计

| 步骤 | 文件 | 行数 | 跨仓库 |
|---|---|---|---|
| 0 决定 | — | — | 否 |
| 1 kind + checkpack | 4 | ~120 | 否 |
| 2 新包 | 5–6 | ~500 | 否 |
| 3 契约文档 | 1 | ~100 | **是**（judge 要按它写） |
| 4 限流 | 1–2 | ~60 | 否 |
| 5 结束判定 | 3 | ~40 | 否 |
| 6 题包 + 指南 | 3–4 | ~300 | 否 |

**没有一步需要改 `heurena-execution`。** 这是选方案 A 最大的好处，也是这次调研最确定的一条。

---

## 七、未确认

| # | 没确认的 | 为什么重要 | 怎么确认 |
|---|---|---|---|
| U1 | **在线判题器每例的时限到底是 CPU 还是 max(墙钟, CPU)** | 规则页说 max（§2.4），但那是**比赛规则**，不是判题器实现。两者对慢机器上的行为不同 | 不公开。对我们的影响：`limits.cpuMs` / `wallMs` 两个都留着就行，不用照抄 |
| U2 | **系统测试的分数怎么进榜单** | ahc030 说每次新提交都重算相对分；绝对分的比赛怎么处理没细说 | 不公开 |
| U3 | **`score.txt` / `result.json` 是否存在** | 三份官方工具包里零命中（§2.7）。**任务描述里的这个前提，我没能证实** | 可能只存在于 AtCoder 内部。**按不存在处理** |
| U4 | **相对分要不要做** | 相对分需要「所有人在同一实例上的分数」，是赛后批量计算。我们的平台是「提交即评」，没有这个批次 | 产品决定。不做相对分的话，榜单就是绝对分排序，简单得多 |
| U5 | **`problems` 表重建的真实风险** | 5 张表引用它。SQLite 的 `ALTER TABLE RENAME` 在 `legacy_alter_table=OFF`（默认）下会改子表里的引用文本，和 `002_tracks.sql` 那种「重建被引用表」不是同一个场景 | 写迁移前先在**生产库的副本**上跑一遍 `foreign_key_check` + 一次全量单测 |
| U6 | **`submissions` 复用选哪条** | ~~Q5 末尾三选一~~ → **已定**：工程题自己一张表（台账 X9）。剩下的是「重评是覆盖还是追加」，见复盘文档 §四 | 已定 |
| U7 | **一百条 record 的实际开销** | 我没测过。1 条 8 KB 的 `files` × 100 × 若干选手，SQLite 和派发队列会怎样 | 写个压测：建 1000 条 record，量 claim 的耗时 |
| U8 | **`max_running_per_problem` 到底是「比赛」还是「评测」** | 名字说的是 problem，实现数的是 `matches`（`versus/advance.py:167-173`）。给新题型复用时必须搞清楚它的单位 | 已经读清楚了（是 match），但**这个命名会误导下一个实现者**，值得改个名或加注释 |
| U9 | **AHC 的 `tester.rs` 交互模型能不能照搬** | 它是「子进程 + 管道 + 每步 flush」，和我们的 `spawn`/`write`/`read_line` 同形。但我们的 `read_line` 限 UTF-8、限行长，AHC 的输入是纯文本所以没问题 | 做第一个单人包时验证 |

---

## 附：这次读了什么

**一手（AtCoder）：**

- <https://atcoder.jp/contests/ahc001/tasks/ahc001_a>、`ahc002` … `ahc008`、`ahc018`、`ahc030`、`ahc050`、`ahc060`、`ahc065`、`ahc070` 的问题页
- <https://atcoder.jp/contests/ahc050/rules>（比赛规则，含计时口径）
- <https://atcoder.jp/contests/ahc050?lang=en>（`Rated Range: All`）
- <https://atcoder.jp/users/tourist/history?contestType=heuristic>（`Performance` / `New Rating` 列）
- 官方工具包三份：
  - <https://img.atcoder.jp/ahc001/ded8fd3366b4ff0b0d7d053f553cdb84.zip>
  - <https://img.atcoder.jp/ahc030/awGA15Om_v3.zip>
  - <https://img.atcoder.jp/ahc050/k1BmZE1o.zip>

**代码（本仓库）：** `core/packs.py`、`core/problems.py`、`core/api.py`、`core/checkpack.py`、
`core/schema.sql`、`dispatch/api.py`、`dispatch/record.py`、`dispatch/schema.sql`、
`versus/*.py`、`versus/schema.sql`、`versus/rules/outcomes.py`、`scheduler.py`、`config.py`、
`api/app.py`、`web/src/api/types.ts`、`web/src/pages/Problem.tsx`。

**代码（执行层）：** `heurena-sandbox/src/heurena_sandbox/validate.py`、`handlers.py`、
`player.py`、`rpc_client.py`、`supervisor.py`、`evaluation.py`、`config.py`、`verdict.py`、
`docs/协议设计.md`。

**文档：** `server-题包格式.md`、`server-数据模型.md`、`server-模块划分.md`、
`契约-work载荷与judge接口.md`、`决议台账.md`、`出题指南.md`、`02-提交格式与资源/评估-资源档位提交.md`。

**这次动手跑过的（[实测]）：**

1. `heurena_sandbox.validate.validate()` 对「一个 side + maxPlayers=1」的载荷 —— 接受。
2. `versus.api.resolve_files` 对单条 `{"player_a.py": {"submissionId": 42}}` —— 返回 `{'a': ...}`。
3. `dispatch.api._literal_players` 同上。
4. 在内存 SQLite 上建全套 schema + 一条 submission，验证上面两条用的是真表。
5. 三份官方工具 zip 解压、读 `gen.rs` / `tester.rs` / `vis.rs` / `lib.rs` / `README`。