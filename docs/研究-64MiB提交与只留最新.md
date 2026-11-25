# 研究：单次 64 MiB、累计 512 MiB、只留最新一份

> 2026-11-25。三条已定：**只保留最新一份 `data.bin`（旧的清掉）、每人每题累计 512 MiB
> （去重后计）、单次 64 MiB**。这份只研究「这样会怎样」，不讨论要不要。
>
> 标注：**[实测]** 这次跑出来的；**[算]** 从代码或实测推的；**[未知]** 没查到。
> 上一轮文档里有几处行号和「信封里有 rpc_client.py」的说法**已经过时/不对**，下面逐条更正。

**结论：64 MiB 作为「选手能传多大」没问题（CPU 上限只要 46.9 MiB），作为「今天能实现的上限」不成立——三条硬冲突，任意一条单独就够卡死它。最严重的是沙箱 RPC 读缓冲的二次方：即使把信封抬到 171 MiB，一次 spawn 也要 130 秒，而评测墙钟只有 80 秒。**

---

## 零、三个附加问题

### 0.1 现有数据怎么适配 —— 纯增列，不回填

```sql
ALTER TABLE submissions ADD COLUMN model BLOB;              -- 老行 = NULL
ALTER TABLE submissions ADD COLUMN model_hash TEXT;         -- 老行 = NULL
ALTER TABLE submissions ADD COLUMN model_bytes INTEGER NOT NULL DEFAULT 0;

CREATE TABLE upload_quota (
  user_id    INTEGER NOT NULL,
  problem_id TEXT    NOT NULL,
  used_bytes INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, problem_id)
);
```

**为什么安全**：`resolve_files`（`versus/api.py:337`）只 `SELECT code`，
**从来没碰过 `model` 列**。老提交 `model_bytes = 0`，不占配额，每人从 0 开始。

**不需要回填**：NULL 的语义就是「这个提交没有模型文件」，正确。

**`model` 置 NULL ≠ 提交不存在**：`is_active` / `code_hash` / `language` 全部保留，
对局流和评分靠这些。

**[实测]** 迁移前：`submissions` 146 行，active 18 行，0 个 active 提交有在飞比赛。
**没有任何一行需要特殊处理。**

### 0.2 允许 `data.bin` 为空吗 —— 必须允许，而且是默认

**如果 `data` 是必填，现在所有提交都会 400**——现在的网页根本不发这个字段。

```
data 缺省 / 空   →  model = NULL, model_bytes = 0
data 非空        →  必须 ≤ 单次上限，否则 400
```

**一个真会踩的坑**：空的时候**不要在玩家目录里写一个 0 字节的 `data.bin`**。
选手的 `os.path.exists("data.bin")` 会返回真，然后 `np.load` 抛一个
和「文件不存在」完全不同的错误。**不写这个文件，让 `exists` 返回 False。**

题面要写：

> `data.bin` 是可选的。不传就是没有模型文件——
> `os.path.exists("data.bin")` 返回 `False`，`"data.bin" in os.listdir()` 也是 `False`。

### 0.3 评测中能提交吗 —— 本人不能，**对手能**

这是 §2.2 的结论，放在这里是因为它决定了 0.1 的迁移是否安全。

`_require_not_in_match` 只查「**本人**在该赛道有没有 queued/running 的比赛」。
一场比赛里你是 `player_b` 时，那场不是你的（`matches.user_id` 是 owner），
**你随时可以重新提交**。

所以迁移（0.1）是安全的——它不清任何东西。
但**清理旧 blob 必须用 §2.3 的判据**，不能用「不是最新」。

---

## 一、硬冲突：64 MiB 和信封上限

### 1.1 信封里到底有什么（更正上一轮的一个前提）

`dispatch/api.py:161-177` 组装 `files`，`/work` 只发这个 dict：

| 项 | 来源 | gomoku **[实测]** | gomoku-reverse **[实测]** |
|---|---|---|---|
| 题包文件（6 个，不含 `meta.json`） | `packs.files()`，`packs.py:122-137` | 60,330 B | 64,505 B |
| `heurena.json` | `dispatch/api.py:177`，44 B（seed 是 32 hex） | 44 B | 44 B |
| 玩家源码 `player_a.<后缀>` / `player_b.<后缀>` | `advance.py:296-302` 的引用 → `resolve_files` 读出 | ≤ 256 KiB/人 | 同 |
| 文件名本身 | `validate.py:121` 也计数 | 几十 B | 同 |

题包 6 个文件的明细（`ls` 实测）：`judge.py` 28,341 / `renju.py` 10,566 / `view.js` 9,260 /
`statement.md` 6,146 / `demo.cpp` 4,010 / `demo.py` 2,007。总量与 `评估-资源档位提交.md`
§H1 记的 59,502 / 63,649 不同——那次没算 `meta.json` 之外的全部或读的是旧文件，**以这次为准**。

**更正：`rpc_client.py` 和 `languages.py` 不在信封里。** 它们是沙箱自己从安装包里
拷进评测目录的（`evaluation.py:199-217`，在 `_write_files` 之后），不经过 Server，
也不计入 `MAX_FILES_BYTES`。上一轮 `评估-资源档位提交.md` §H1 把它们算进去了，偏大 22 KB。

### 1.2 上限在哪、怎么数

`heurena-sandbox/src/heurena_sandbox/config.py:137` `MAX_FILES_BYTES = 64 << 20`（64 **MiB**）。
检查在 `validate.py:105-125`：`total += len(content.encode())`（:120）+ 文件名（:121），
`total > MAX_FILES_BYTES` 就拒整个任务（:122）。**它数的是进程里持有的那个字符串**，
不是线上 JSON 的字节。

**关键：今天的协议没有二进制通道。** `validate.py:114-116` 要求每个 value 是 `str`；
unisolate 的 `api.py:409-411` 和 `shim.py:336-350` 也要求 `str`。所以 `data.bin` 只能以
**base64 文本**进 `files`，64 MiB 二进制 = **85.3 MiB 字符串**（4/3）。这也意味着
`validate.py` 数的是 85.3 MiB，不是 64 MiB。

### 1.3 算术

| 场景 | 信封总量 | 对 64 MiB 上限 |
|---|---|---|
| 今天（无模型） | 0.06 MiB | 通过 |
| 每人 16 MiB 二进制（21.3 MiB base64） | 42.7 MiB | 通过 |
| 每人 24 MiB 二进制（32 MiB base64） | 64.06 MiB | **超 60 KB** |
| **一人 64 MiB、另一人空** | 85.4 MiB | **超 21.3 MiB** |
| **两人各 64 MiB** | **171.2 MiB** | **超 107 MiB（2.67 倍）** |

**[算]** 按 base64 计，当前信封下每人二进制上限 = (64 MiB − 60,436 B) / 2 × 3/4 =
**23.98 MiB**。所以：

- **上一轮建议的 24 MiB 也过不了**，差 60 KB。这是「两个数分别定、没在同一张表上算」的又一例。
- **64 MiB 单次连一个玩家都装不下**，差 21.3 MiB。就算改成「解码后计数」的新协议，
  64 MiB + 题包 60 KB 也超 60 KB。**两种计数法都不成立。**

### 1.4 撞了会怎样

`validate.InvalidTask` → `supervisor.py:127-131` → `_report_invalid`（`supervisor.py:399-414`）
回 `internal_error: dispatch rejected: ...` → `dispatch/api.py:229` 走 `_failed`，
record 结成一个**没有 verdict 的失败局** → `advance.py:249-268` 连数 3 次 →
比赛 `aborted / repeated_failure`（`advance.py:235-243`）。

**提交是成功的，比赛每局都失败，选手看到的是「比赛中止」，不是「模型太大」。**
上一轮 §H1 描述的这条链路今天一字未变，我重核过行号。

### 1.5 抬信封要抬到多少

**[算]** 每人 64 MiB 二进制需要 `MAX_FILES_BYTES ≥ 2 × 85.3 MiB + 60 KB = 170.7 MiB`。
抬了之后立刻撞第二条（下一节），所以这个选项**在修 RPC 之前不可用**。

---

## 二、「只保留最新一份」的边界

### 2.1 派发时是重新查库，不是快照

`records.files` 存引用（`advance.py:296-302`）：`{"player_a.py": {"submissionId": 42}}`。
`resolve_files`（`versus/api.py:318-350`）在**每次 `/work` 时**重新 `SELECT code FROM
submissions WHERE id=?`（:337）。所以：行在、`model` 列被清 → 派发出去的玩家**没有
`data.bin`**，而代码照常。

### 2.2 「比赛中不能换代码」只挡住了本人，没挡住对手

`put_submission` 的守卫是 `_require_not_in_match`（`versus/api.py:137`，定义 :480）：
只查**这个人自己**在该赛道有没有 queued/running 的比赛。

**但一场比赛里你是 `player_b` 时，那场比赛不是你的**（`matches.user_id` 是 owner）。
你随时可以重新提交，此刻你的旧 submission 正被别人的 record 引用着。

**[实测，生产库 3025 条记录]**：

| 检查 | 结果 |
|---|---|
| record 状态 | 全部 `finished`，**0 条在飞** |
| owner 在 record 生命周期内重新提交 | **0 条**（守卫有效） |
| **对手（player_b）在 record 生命周期内重新提交** | **2 条** |
| 其中「重新提交发生在派发**之前**」 | **1 条**（record 157：提交 01:37:08，派发 01:37:33） |
| record 寿命 | 平均 28 s，**最长 31,591 s（8.8 小时）** |

record 157 就是反例：如果按字面「新提交时清掉旧 blob」，01:37:08 会清掉 submission 22
的模型，25 秒后这局派发时 player_b 手里没有 `data.bin`。他的程序读文件失败 →
`_refine` 判违规（`judge.py:500-563`）→ `settle._void` **冻结他本人并中止他自己的比赛**
（`settle.py:219-228`）。**他没做错任何事，是平台删了他的文件，然后判他违规。**

### 2.3 所以判据必须是什么

**不是「不是最新」，是「没有任何在飞记录引用它」。**

```
可以清 blob 当且仅当：
    is_active = 0
AND 没有 state ∈ {created, dispatched} 的 record 引用这个 submission id
```

- 行本身永远不删（`records.files` 存 id，`game_detail` 读 `code_hash`/`language`）。
- 8.8 小时的 record 说明这个窗口**不受秒级约束**，不能靠「提交时顺手清」蒙混。
- **成本 [实测]**：`json_each(records.files)` 全表扫 3025 行 **7.25 ms**；带
  `submissionId=?` 的检查 **0.097 ms**。在飞记录通常是 0 条，所以常见路径是一次
  索引 count，几乎免费。
- 时序安全：清 blob 和新建 record 都走 `BEGIN IMMEDIATE`（`core/db.py:62`），同一个写锁
  串行化，不存在「查完到清之间又冒出一条 record」。

### 2.4 清掉之后丢的是什么

只丢「回放时下载当时的模型」。`game_detail` 读 `code_hash`/`language`（行上，不读 blob），
棋盘在 `outcome.data` 里。**回放本身不受影响。** 界面上要显示「这条提交的模型已清理」。

---

## 三、64 MiB 穿过的每一层

每条都问：上限多少、64 MiB 会不会撞、撞了会怎样。[实测] 除注明外为本机
（Windows CPython 3.12.10 / WSL Ubuntu 24.04）。

| # | 层 | 上限 | 64 MiB 会不会撞 | 实测成本 / 症状 |
|---|---|---|---|---|
| 1 | Caddy（生产入口） | **无**（`heurena-deploy/local-dev/heurena_routes.caddy:17` 只有 reverse_proxy，没有 `request_body`） | 不拦 | 85.3 MiB body 直接进后端 |
| 2 | uvicorn 0.54.0 | **无 body 上限**（只有 `h11_max_incomplete_event_size`，那是 header） | 不拦 | 同上 |
| 3 | `body_of`（`api/app.py:145-152`） | **无** | 不拦 | `json.loads` 85.3 MiB **0.09–0.11 s**，在**事件循环**上；峰值持有 body+str+bytes ≈ **235 MiB** |
| 4 | `code_max_bytes`（`config.py:39`） | 256 KiB | 只管 `code`，与模型无关 | 新上限要单独加，且检查在解析之后（`versus/api.py:127`） |
| 5 | b64decode + sha256 + 大小检查 | — | — | 0.11 s + 0.015 s + 0.033 s，都在**数据库线程**上 |
| 6 | SQLite 写入 | 无 | 不撞 | **0.32–0.40 s**，WAL +64.5 MiB；`BEGIN IMMEDIATE` 持写锁 **0.4 s**，期间调度器和所有写请求等着 |
| 7 | SQLite 读回 | 无 | 不撞 | 0.074 s |
| 8 | 派发 payload 组装 | 无 | 不撞 | 两人各 64 MiB：2×b64encode 0.41 s + dumps 0.33 s；**tracemalloc 峰值 512 MiB** |
| 9 | `/work` 序列化 | 无 | 不撞 | `JSONResponse`（`api/app.py:617`）对 171 MiB payload **0.29 s**，在事件循环上 |
| 10 | 网络（WSL↔Windows 192.168.1.107） | — | 不撞 | 170 MiB 走 **1.17 s**（curl） |
| 11 | 沙箱 HTTP 读 | 无（`server.py:169` `response.read()` 整块） | 不撞 | json.loads 170.7 MiB 0.25 s；validate 循环 0.067 s；**进程 maxrss 608 MiB**（服务 cgroup `MemoryMax=infinity`，实测） |
| 12 | 沙箱写评测目录 | 无 | 不撞 | 171 MiB 文本 **0.158 s**。**`/tmp` 是 ext4 不是 tmpfs**（`df -T`：/dev/sdd），上一轮 §四.2 的 tmpfs 担心在这个部署上不成立 |
| 13 | **Judge→沙箱 RPC** | **无行长上限**（`rpc.py:243` 明说故意不设） | **撞** | `rpc.py:212` `self._buffer += chunk` 二次方。**21.3 MiB 0.70 s / 42.7 MiB 5.2 s / 85.3 MiB 29.6 s / 171.2 MiB 130 s** |
| 14 | unisolate spec 管道 | 无 | 不撞 | 89 MB 写阻塞 0.156 s（有并发读）；读端 0.40 s，线性 |
| 15 | shim 写玩家 tmpfs | 无 | **撞内存预算** | `shim.py:244` 在子进程私有 mount namespace 里挂 tmpfs，`shim.py:248-255` 写文件、0444，**第 5 步才进 cgroup（:259-266）**。160 MiB 页记在沙箱服务头上，不在玩家 `memMb` 里 |
| 16 | 玩家内存 | gomoku 256 MB / reverse 128 MB（`judge.py:91` / `:139`） | **撞** | 见 §五 |

### 13 号是那条真正卡死的

一次评测每人一次 spawn（`judge.py:664-668`），10 局 × 2 人 = **20 次**。85.3 MiB 的
spawn 行要 29.6 s——已经吃掉 gomoku-reverse 的整个评测墙钟（`2 × 20 s = 40 s`，
`meta.json` 的 `estimatedDurationMs` × 2，`dispatch/api.py:185`）。171.2 MiB 要 130 s，
gomoku 的 80 s 也不够。

**症状**：Judge 阻塞在 `sendall`/沙箱阻塞在复制缓冲，评测墙钟先到 → `wall_killed`
（`verdict.py:107-110`）→ 一局没有 verdict 的失败 → 三次后比赛 aborted。
**和「模型太大被拒」是同一个终点，但更难查：日志里只有 wall_killed。**

**[实测]** 同一段逻辑改成 `bytearray.extend` 后 171 MiB 是 0.57 s 量级（上一轮测过）。
**但那在执行层，改完必须 `systemctl restart heurena-sandbox`。**

---

## 四、安全

| 项 | 结论 | 依据 |
|---|---|---|
| **文件名固定** | zip slip / 保留名覆盖 / 同名条目 / Windows 歧义 **全部不存在** | 名字由平台给（`data.bin`）；`validate.py:130-143` 拒 `/ \ \0 \n \r`、`.`、`..`，`data.bin` 通过 |
| **玩家覆盖 Judge** | **不存在**，前提是键名固定 | `dispatch/api.py:176` 是同名玩家赢，但玩家文件名来自 `advance.py:530-541`。题包若自带 `data.bin` 会被玩家盖掉——那是出题人的问题，不是选手 |
| **npz = zip** | 平台**不解压**，原样存原样发 | `server/src` 里没有 `zipfile/gzip/zlib`（grep 无命中）；`resolve_files` 只做字符串搬运。炸弹在**选手自己的 256 MB 里**炸，判他自己违规 |
| **重复上传烧配额** | 512/64 = **8 次**满额。去重按 sha256，同一份文件重传免费 | 只害自己。但**重新保存一遍（字节变了）就重新计费**，题面要说 |
| **配额挡不住传输成本** | 配额只管「收下的字节」。超额的 64 MiB 上传仍然要走完 235 MiB 峰值 + 0.5 s 数据库线程 | 全仓库没有任何限流（grep 无）。**同一账号可以无限次发 64 MiB 被拒的请求**，每次让事件循环停 0.1 s、数据库线程停 0.5 s |
| **内存放大** | 上传路径 235 MiB；派发组装 512 MiB [实测 tracemalloc]；沙箱进程 608 MiB [实测 maxrss]；judge 267 MiB/一个模型 [实测] | 都不在玩家 `memMb` 里。judge 在评测 cgroup（1152 MB）里，两个模型 + 两个玩家 512 MB 会逼近上限 |
| **tmpfs** | 每人 85.3 MiB 文本，写于进 cgroup 之前 | 机制在代码里（`shim.py:244-266`）；**页记到哪个 cgroup 没有端到端实测**。准入（`budget.py:47-63`）只算 `memMb`，看不见这 170 MiB |

**一句话：固定文件名把 zip 的八类攻击砍到零，剩下的都是「自己害自己」和「平台自己吃内存」。**

---

## 五、可玩性

### 5.1 64 MiB 装得下什么

实测（fp16 + zlib，真实 policy head，采信 `研究-data.bin与算力调配.md` §4.2）：

| 网络 | 参数 | fp16+压缩 | 5 s CPU 预算占用 |
|---|---|---|---|
| 256×16 | 956 万 | 16.8 MiB | 32.8% |
| **384×20** | **2657 万** | **46.9 MiB** | **88.3%** |

**CPU 能跑的最大模型是 46.9 MiB，64 MiB 多出 17 MiB，买不到更大的网络。**

### 5.2 但玩家内存先撞

**[实测]** `import numpy` 后 RSS **24.6 MiB**（numpy 2.5.5，单线程 BLAS）。

| 题 | 玩家内存 | 64 MiB 模型的账 |
|---|---|---|
| gomoku | 256 MB | base64 文本 85.3 + 解码后 64 + numpy 25 + 解释器 10 ≈ **184 MB**，剩 72 MB 给激活值 |
| **gomoku-reverse** | **128 MB** | **装不下。** 光文本+解码就 149 MB |

而且今天的实现方式下，**玩家目录里躺的是 base64 文本**（`files` 只能是 `str`），
选手要自己 `base64.b64decode`——**这 0.11 s 和解码期的 149 MiB 都算他自己的 CPU 和内存**。
撞内存 → `mem_exceeded` → 判违规冻结（`judge.py:150-157`、`settle.py:219-228`）。

**所以 64 MiB 在 gomoku-reverse 上不是「给多了」，是「用不了」。**

### 5.3 512 MiB 够不够

| 打法 | 次数 |
|---|---|
| 每次 64 MiB（满额） | 8 |
| 每次 46.9 MiB（CPU 允许的最大网络） | 10.9 |
| 每次 16.8 MiB（956 万） | 30.5 |
| 一条真实训练曲线（上一轮模型：51 次、330 MiB） | **够，剩 182 MiB** |

**和上一轮 256 MiB 的对比**：256 只够 5.5 次满额、差那条曲线 74 MiB；512 翻倍后曲线有余量。
去重实测口径仍是上一轮的 **27%（144 份里 39 份完全重复）**——本轮未重测。

---

## 六、配额怎么算才不自相矛盾

三条放在一起，只有一种读法能自洽：

| 条 | 管什么 | 不管什么 |
|---|---|---|
| 只保留最新一份 | **磁盘**：每个 (user, problem, track) 最多一份 blob 在盘上 | 不管配额 |
| 累计 512 MiB（去重） | **策略**：这个人在这个题上还能传多少 | **不退还**，覆盖旧文件也不退 |
| 单次 64 MiB | 一次上传的大小 | 不管总量 |

**必须写死的一条：覆盖不退款。** 否则「只留最新」+「退款」= 无限次免费覆盖，配额归零。

**这条设计带来的一个真收益**：磁盘从上一轮担心的 250 GiB 降到**活跃提交数 × 64 MiB**。
实测 SQLite 会复用页：删掉 64 MiB blob 再插 64 MiB，文件稳定在 64.1 MiB（连做 3 轮，
`freelist_count` 16400→0），5 份活跃 = 320.3 MiB。100 人 × 2 题 × 2 赛道 × 64 MiB
= 25.6 GiB 最坏，C: 剩 110 GB [实测]，装得下。

**但备份是整库拷贝**（`heurena-data/backups/` 现有 344 MB，5 份）：库变成 1 GB，
每份备份就是 1 GB。VACUUM INTO 本身不贵（18 MiB 库 0.081 s；含 64 MiB blob 0.141 s）。

**两个必须回答的语义问题**（不是实现细节）：

1. 配额是 per (user, problem) 还是 per (user, problem, **track**)？每道题有 `ai` / `human`
   两条赛道（`meta.json` 的 `tracks`）。用户说的是「每题」，那就是两条赛道共用一份额度。
   human 赛道不传模型，实践上不冲突，但要写进题面。
2. 传一个空 `data`（纯搜索解法）扣 0 字节，且玩家目录里**不写**这个文件
   （写 0 字节会让 `np.load` 报一个和「文件不存在」完全不同的错）。

---

## 七、题面该怎么说

```
每道题你可以传一个模型文件 data.bin，单次最多 64 MiB。
每题累计 512 MiB 的额度，按 sha256 去重，用完了不能再传。

  - 同一个文件传两次只算一次
  - 覆盖旧文件也扣额度，旧的不会退给你
  - 平台只保留你最新的那一份；旧提交点进去会显示「模型已清理」
  - 不传 data.bin 是合法的（纯搜索解法）

换算（fp16 + zlib，实测）：
   956 万参数  16.8 MiB  -> 约 30 次
  2657 万参数  46.9 MiB  -> 约 10 次
另外：2657 万参数已经是 CPU 预算的 88%，再大的网络传得上去也跑不完一局。

⚠️ 如果你的程序要读 data.bin：
  - gomoku-reverse 每方只有 128 MB 内存。64 MiB 的模型加上一份解码副本
    就已经超了，会被判内存超限（记违规）。这道题建议不超过 32 MiB。
  - numpy 的线程数必须在 import 之前设成 1，否则 import 就崩。

建议在本地训练到满意再上传。
```

**最后一句是诚实的**：512 MiB / 64 MiB = 8 次满额，这个设计确实在说「想清楚再传」。
但它不是「只许传 8 次」——真实训练曲线（330 MiB/51 次）装得下，8 次是**每次都传满**才会遇到的边界。
真正要说清楚的是「覆盖不退款」和「旧模型会被清」，这两条选手猜不到。

---

## 八、没验到的

| 项 | 状态 |
|---|---|
| tmpfs 页记到哪个 cgroup | 机制在代码里（`shim.py:244-266`），**端到端没测**；上一轮 §S5 测过「cgroup 外写 tmpfs 不涨 memory.current」，我没复跑 |
| Caddy 处理 85.3 MiB 请求体的内存 | 无 `request_body` 限制，Caddy 自己会缓冲多少 **[未知]** |
| 浏览器端 85.3 MiB base64 的内存与超时 | `web/` 是用户手写，只读未改；前端现在还是 `JSON.stringify({code, language})`（`client.ts:63-68`） |
| 300 份活跃 64 MiB blob 的库 | 只测到 5 份 = 320.3 MiB，线性外推 |
| 真沙箱里端到端跑一个 64 MiB 模型 | 没有实现，跑不了。numpy RSS 和 judge/沙箱 RSS 是分段实测 |
| C++ 选手读 `data.bin` | `fopen/fread`，理论上没问题，没测 |
| 抬信封后准入是否会误判 | 沙箱准入按 `memMb`（`budget.py:47-63`），170 MiB 的 tmpfs 不在里面；改不改准入是设计决定 |

---

## 九、判断

**硬冲突三条，按严重度：**

| # | 冲突 | 数字 | 要动什么 |
|---|---|---|---|
| **1** | **RPC 读缓冲二次方** | 85.3 MiB **29.6 s**，171.2 MiB **130 s**；评测墙钟 40–80 s | `rpc.py:212` 一行（`bytes`→`bytearray`），**在执行层** |
| **2** | **信封装不下** | 两人 64 MiB = 171.2 MiB vs 64 MiB；**一人 64 MiB 就超 21.3 MiB** | `config.py:137` 抬到 ≥170.7 MiB，**在执行层**，重装 + 重启 |
| **3** | **没有二进制通道** | 全程 `str`，64 MiB → 85.3 MiB 文本，玩家自己解码；reverse 128 MB 装不下 | 改协议要动沙箱 validate/evaluation + unisolate shim + Server，三个部署面 |

**一条软冲突（但会伤到人）：** 「只留最新」按字面在提交时清旧 blob，会打中「对手在你
record 在飞时重新提交」这条路径。生产 3025 条里出现 1 次（record 157），而且 record 最长
能挂 8.8 小时。**判据必须是「无在飞记录引用」，不是「不是最新」。** 检查成本 0.097 ms。

**还有一条仍然是事实的（上一轮就写了，今天没变）：** 两个 Judge 的 spawn 只发
`lang.files(source) + renju.py`（`judge.py:664-668`，reverse `:700-704`），
`data.bin` 到不了选手手里。**不改 Judge，整条链就是「上传成功、每局 FileNotFoundError」。**

**64 MiB 站不站得住：**

- 作为**数字**站得住，而且偏松：CPU 只允许 46.9 MiB，64 MiB 多出的 17 MiB 买不到东西。
- 作为**今天能实现的上限**不站得住：三条硬冲突，且 1 和 2 在另一个仓库。当前信封下
  能实现的上限是 **23.98 MiB**——而 24 MiB 就差 60 KB 过不了。
- 作为**一道题的可用上限**：gomoku 勉强，gomoku-reverse（128 MB/方）用不了。

**如果 64 MiB 不动，顺序是：先修 RPC（执行层）→ 抬信封到 170.7 MiB（执行层，重装重启）
→ 改两个 Judge 转发文件（题包）→ Server 加请求体预检和引用判据。**
每一步单独做都没有收益，而且前两步部署顺序反了（Server 先发 171 MiB、老沙箱拒收）
就是「每一局都失败、提交却成功」——最难查的那种。上一轮 H5 的教训没变：三个部署面，
每一步都会静默过期。