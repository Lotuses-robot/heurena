# 架构设计：基于 isolate 的评测系统

> 2026-11-25。**设计，不是实现。**
>
> 前提已定：选 isolate（`决策-isolate还是nsjail.md`），五条能力已验
> （`Spike报告-isolate.md`）。这份补的是它们没回答的：**judge 跑在哪、box 谁管、
> 内存怎么算、编译和运行怎么分、文件怎么进去**，以及**现在的后端设计哪里不好**。
>
> 标「实测」的都是我 2026-11-25 在 WSL 上跑的，明细见文末附表。没标的是读代码或引用。

---

## 零、结论与关键决定

| # | 决定 | 一句话理由 |
|---|---|---|
| **1** | **judge 在沙箱外，由一个独立的「评测驱动」进程居中**（选项 C） | judge 要阻塞在管道读写上，塞进 Server 会卡死单事件循环；驱动崩溃的代价又比 judge 崩溃小 |
| **2** | **不写 box 目录，把评测目录 bind 成 `/box`** | box 目录归 root 且非 root 写不进；且 box 默认可写，玩家能覆盖宿主写进去的文件——两条都是实测 |
| **3** | **`totalMemoryMb` 拆成 `playerMemMb` + `judgeMemMb`，删掉「评测总预算」** | `--cg-mem` 是 per box，没有总预算这个原语；而且现在这个字段已在承担两件不相干的事 |

**最严重的问题**：`totalMemoryMb` 一个字段同时是 cgroup 天花板和 admission 预留，
两者最优值差 **7.8 倍**。这不是 isolate 带来的，现在就存在——但换执行层是**唯一一次
能不流血修它的时机**（`设计-评测资源调配.md` 有实测）。

**迁移能不停服。** §五：旧服务继续跑，新驱动先只接测试 token，按题灰度切换。

---

## 一、现在的设计有什么不好

### 1.1 一个字段，两件事，差 7.8 倍

`meta.json` 的 `totalMemoryMb: 1152` 同时流向两处：

| 用途 | 代码位置 | 需要多大 |
|---|---|---|
| cgroup 天花板 | `dispatch/api.py:185` → `killLimits.memMb` | ≥ 最坏情况（两个编译器 583 MB 实测） |
| admission 预留 | `heurena-sandbox/.../budget.py:47` `can_accept` | 实测 p95 只要 147 MB |

**代价**（2805 局生产数据）：一半时间机器空着；加第三道题时 `5 槽位 / 6 需求`，
表现是**每场等一轮冷却**——不是报错，是永久降速。新架构要重写信封，这是修它的窗口。

### 1.2 `/work` 每次 spawn 是新建 tmpfs，编译产物传不过去

依据：`shim.py:244` 每次挂一个新 tmpfs，两次 spawn 之间什么都不留。所以「编译/运行权限分开」
在现执行层做不到，只能靠 `/proc/<pid>/exe` 观察者 + chmod（`评估-编译与运行权限分离.md` §六）。
isolate 的 box 持久，这条**直接消失**。

### 1.3 `records.files` 存 `{"submissionId": N}` 是好的，但它和新流程冲突

**好的那半要保留。** L63 把 `records.files` 从存代码改成存 id，`versus/api.py:318` 的
`resolve_files` 派发时读回来；注释记了理由：旧做法 10 行 131 KB、47 ms 里 37 ms 只为算 hash。

冲突在于它是为「HTTP 信封要装下代码」设计的，产物是 `dict[str, str]` 要塞进 JSON。
换成 isolate 后**文件根本不过信封**（实测 `/box` 可绑任意宿主目录），`resolve_files`
退化成「id → 一个文件路径」，**不再把 64 MiB 读进内存再序列化**（§3.5）。

### 1.4 HTTP 长轮询仍然正确——**这条别改**

依据：Sandbox 在 WSL 里没有对外地址（`协议设计.md` §一），换成 isolate 后约束仍在（它不会让
WSL 获得可达地址）。长轮询本身是存活证明（S34），30 秒 hold 让「有任务」延迟接近零。
**要改的不是机制，是 payload**（§3.5）。

### 1.5 派发状态机、以及 `dispatch/` 对 `versus/` 的零依赖——都保留

`dispatch/record.py` 的五个原语和三条不变量（key 唯一、
`WHERE key=? AND state='dispatched'` 的原子性、重派复用同一行）与执行器无关，
一字不改仍成立。**这是现有设计里最值得保留的部分**；换 isolate 最容易犯的错是顺手重写它。

`work()` 用注入的 `resolve_files`（`dispatch/api.py:174`），`grep versus dispatch/` 零命中。
边界很好，但 `resolve_files` 的注入形状要跟着 §3.5 改。

### 1.6 `estimatedDurationMs` 的语义在 isolate 下会漂移；另有一处死代码

`checkpack.py:327` 用 `2 × estimatedDurationMs` 算评测墙钟，`dispatch/api.py:157` 算
`deadline_at`；judge 自己还有一份 `LIMITS.wallMs`（`gomoku/judge.py:91` = 60 s），
`checkpack.py:328` 只检查了这一层。isolate 之后每个玩家一个独立 `--wall-time`，judge 还要
中间转发，**时钟关系从三层变四层**，现有检查覆盖不到。

（顺带：`problems/gomoku-reverse/judge.py` 有两份 `SIZE`/`LIMITS`（`SIZE` 在 `:70` 和 `:104`，`LIMITS` 在 `:91` 和 `:139`），
后者覆盖前者。行为正确，但前一份是死代码还写着「10 秒」。**我没动它**——它在
`git status` 的已修改文件里，可能是你正在改的。）

---

## 二、新架构

```
Server（不需要 root）
  ├── versus/       匹配、rating、提交        ← 不变
  ├── dispatch/     派发、收回、结算          ← 状态机不变，信封变
  └── core/         题包、数据库              ← 不变
        │ ① HTTP 长轮询（不变）
        ▼
heurena-eval（WSL，普通用户，isolate 组）    ← 新的：评测驱动
  ├── 轮询 /api/sandbox/work
  ├── 分配 box id、把评测目录 bind 成 /box
  ├── 起 judge（沙箱外，普通用户）
  └── 每个 RPC 请求 = 一次 isolate --run（一个 box，一条管道）
        │ ② unix socket（和现在同一套 RPC 词汇）
        ▼
judge.py（沙箱外，受信）
  └── rpc_client.Sandbox → spawn / write / read_line / kill / wait / finish
        │ ③ isolate --run，stdin/stdout 继承
        ▼
isolate（setuid root，per box 一个 uid）
  └── 玩家进程（uid 100000+N，cgroup 限额）
```

**驱动不认识游戏规则，judge 不认识 box 怎么来，Server 不知道 isolate 存在。**
驱动取代 `heurena-sandbox` 的监督者角色，但薄得多——它不再自己实现隔离。
身份上只有 isolate 是 setuid root，其余三个都是普通用户。

---

## 三、关键设计决定

### 3.1 judge 跑在哪

**判据是实测的**：judge 的核心是「写一行、阻塞读一行」（`gomoku/judge.py:220-221`，
一局最多 225 轮 = 450 次往返）。**选项 A（judge 在 Server 侧）不行**：Server 是单事件循环 +
单 SQLite 线程（`server-架构设计.md` §二），阻塞读写要么卡死事件循环（§2.2 实测：3 个并发
`/ladder` 每个 1.31 s），要么丢线程池——那和独立进程只差在没有隔离。而且 judge 是题目代码，
可能死循环/吃内存，**进程边界是免费的隔离**。**选项 B 不行**：setuid 后没法再提权。

**选 C。A 和 C 的区别不在「judge 在哪」（都在沙箱外），在谁持有 box 和目录：**

| | A：judge 直接调 isolate | **C：驱动持有 box，judge 走 RPC** |
|---|---|---|
| box id 谁管 | judge（题目代码） | **驱动（平台代码）** |
| 目录谁建谁删 | judge | **驱动** |
| 泄漏谁负责 | 题目作者 | **驱动，一处** |
| 换一道题改什么 | judge，可能改错 box 管理 | **只改 judge** |
| judge 崩了 | box 泄漏 | **驱动杀 box、清理** |

**关键**：C 让 judge 的接口**和现在一模一样**——`rpc_client.Sandbox` 的六个 op 一个字不改。
实测 `--processes=1` 下 stdin/stdout 继承，两个 box 交互 **0.27 ms/对往返**
（比现在 unisolate 的 4.24 ms 还快）。所以迁移成本是「换执行层」，不是「换 judge」，
**两个现有题包不用重写**。

### 3.2 box id 管理

**驱动分配，一个评测两个 box**（`--run` 一次只能跑一个程序，实测第二个报
`This box is currently in use by another process`；`--processes=N` 是允许 fork，不是两个独立程序）。

| 问题 | 答案 | 依据 |
|---|---|---|
| 唯一性 | 驱动内整数计数器，0 递增到 65535 回绕 | 实测 `--box-id=65536` 报 `out of range (allowed: 0-65535)` |
| 并发上限 | **不是 65536，是内存**（§3.3）；uid 池 `isolate:100000:65536` 够用 | 实测 `/etc/isolate` 的 `subid_user = isolate` |
| 号段 | 建议固定 1000–1999，**只清这个号段** | 机上 `/var/lib/isolate/0` 是 spike 留下的，清全盘会伤别人 |
| 运行用户 | **固定一个用户**（`isolate` 组成员），全程不换 | 实测：box 归创建者，root 建的 box 别的用户跑报 `This box belongs to a different user` |
| 泄漏 | 驱动装 SIGTERM handler 先 cleanup；启动时清扫号段 | 见下 |

**泄漏不是理论问题，实测撞到四条**：

1. **驱动被 SIGKILL，玩家还活着**——isolate 父进程死了子进程不跟着死。
2. **`--cleanup` 会被残留玩家挡住**：返回 **2**（`Cannot remove control group ...: busy`），
   cgroup 和目录都还在。第一次 cleanup 会杀掉残留玩家，所以清理循环要「失败再试一次」。
3. **box 归创建者**：root 建的 box 别的用户跑报 `This box belongs to a different user`。
   → 驱动必须固定一个用户，中途换用户会让所有旧 box 不可用。
4. **玩家 cgroup 不在 `heurena-sandbox.service` 里**（在
   `/isolate.slice/isolate.service/box-<id>`），所以 `systemctl stop` **杀不掉残留玩家**，
   启动清理必须真扫目录。

（实测：box 目录里的普通文件、子目录、宿主写的文件，cleanup **都能**带走。
真正挡住的只有「cgroup 里还有活进程」。）

**不池化 box**：init+cleanup 合计 1.34 ms，池化只会引入「有上一个评测的残留」这个 bug 面。

### 3.3 内存预算

```
每个玩家：--cg-mem = playerMemMb × 1024      （单位是 KB，实测）
judge：不在任何 box 里，**不受 cgroup 限制**（沙箱外的受信代码）
驱动 admission：sum(每个 playerMemMb) + judgeMemMb
```

用户定的「每人 512 MB」直接对上：`meta.json` 从 `totalMemoryMb: 1152` 改成
`playerMemMb: 512`（+ 可选 `judgeMemMb: 64`）。

**必须写进设计的实测坑：编译污染运行的内存读数。** 同一个 box 先编译（`--cg-mem=4G`）
再运行（`--cg-mem=512M`），运行的 `cg-mem` 报 **173664 KB**，而 `max-rss` 只有 7316 KB——
多出来的是编译留下的 page cache。更糟的是 **`cg-oom-killed` 也会残留**（§3.4）：
一个健康的运行会被误判成 OOM，**玩家的正常对局变成「过载」失败**。

- **两阶段之间插一次 `--init`**（实测 0.85 ms；清掉 cg-mem 和 oom 标记，**不碰外部绑定目录**）。
- **不要用 `cg-mem` 当「玩家用了多少内存」上报**，用 `max-rss`。
- **编译的内存和运行的内存是两个数**。现在 `languages.py:163` 用 `max(base, 512)` 混成一个；
  编译峰值实测 `<bits>` 181 MB、Eigen 291 MB，应按编译最坏情况单独给。

### 3.4 编译/运行两阶段

**同一个 box，两次 `--run`，两套参数。** 实测通过：

```bash
# 编译：可写、大内存、多进程
isolate --box-id=N --cg --processes=128 --cg-mem=4194304 --time=20 --wall-time=40 \
        --run --dir=box= --dir=box=$EV:rw -E PATH -- \
        /usr/bin/g++ -O2 -std=c++17 /box/main.cpp -o /box/prog
# 重开 cgroup：清掉编译的 page cache 和 cg-oom-killed（实测必要，见 §3.3）
isolate --box-id=N --cg --init
# 运行：只读、单进程、小内存
isolate --box-id=N --cg --processes=1 --cg-mem=524288 --time=5 --wall-time=10 \
        --run --dir=box= --dir=box=$EV --meta=$EV/meta.txt -- /box/prog
```

**实测的坑（全部踩过）：**

| 坑 | 真相 |
|---|---|
| `--run` 位置 | 必须在 `--dir` **之前**，否则 `Please specify an isolate command` |
| `--dir=box=` | **必须**删默认规则，否则默认 `box=./box:rw` 生效、玩家可写（实测） |
| 只读怎么表达 | **没有 `:ro`**，不给 `:rw` 就是只读（实测写被拒） |
| 删默认规则后 cwd 失效 | 默认 cwd 是 `/box`，删了就 `Cannot change current directory`；**绑定外部目录作 `box=` 时不触发**（cwd 仍是 `/box`，实测） |
| `-E PATH` | 编译需要（spike：`collect2: cannot find 'ld'`） |
| **`cg-oom-killed` 会跨 `--run` 残留** | 同一个 box 第一次 `--run` 被 OOM，**第二次健康的 `--run` 的 meta 里仍然有 `cg-oom-killed:1`**（实测）。两次 `--run` 之间重新 `--init` 一次就清掉，而且**不会碰外部绑定的目录**（实测：目录文件都还在） |

**退出码有信息量**（见 §3.3 的 `--init` 说明）：0 = 程序正常结束；1 = 程序非零退出 /
被信号杀 / 被超时杀；**2 = isolate 自己出错**（box 不存在、归别人、cleanup 时 busy）。
**所以「执行层 bug」和「玩家的问题」靠退出码就能分开**，再细的分类才读 `--meta`：

| meta | 含义 |
|---|---|
| `status:RE` + `exitcode:N` | 程序自己退出 N（**包括 runner 的 2 = 编译失败**） |
| `status:SG` + `cg-oom-killed:1` | 被 OOM 杀（**isolate 唯一的 OOM 判据**，但见 §3.3：会残留） |
| `status:TO` + `killed:1` | 超时被杀 |
| `status:XX` | isolate 内部错误（挂载失败等） |

**编译失败和运行失败怎么分（`exit 2` 不变量要重做）**：现在 `runner.py` 编译失败
`sys.exit(2)`、`execv` 成功后 runner 不存在，所以「退出码 2」只能是编译失败
（`gomoku/judge.py:170`）。isolate 之后编译是**独立一次 `--run`**，跑的是 g++
本身——g++ 非零就是编译失败，**不需要 `exit 2` 这个约定，这是真正的简化**。

但要注意：**编译发生在「运行之前」**，而 `gomoku/judge.py:664` 的 `box.spawn` 假设
「spawn 返回 = 进程起来了」。**驱动应把「编译+运行」封装成一次 `spawn`**（对 judge 透明，
两个题包不改）；否则两个题包都要改。

### 3.5 文件怎么进去

**决定：不写 box 目录，绑定一个宿主目录。** 实测三条：

| 做法 | 结果 |
|---|---|
| 写 `/var/lib/isolate/<id>/box/` | 归 **root**、`drwx------`，**非 root 写不进**（驱动要 root 才能写） |
| 同上，驱动以 root 跑 | 能写，但**玩家能覆盖**（宿主写 `hello`，玩家写 `OVERWRITTEN`，宿主看到后者） |
| **`--dir=box=$EV`（绑外部目录）** | 目录归驱动；只读、不可覆盖（实测） |

**所以绑定外部目录不是「省事」，是「不用 root 写 box」和「玩家改不了输入」两件事同时成立。**
box 目录本身只由 isolate 管，驱动碰都不碰。

```
$EV/          驱动建，0700
  ├── a/      玩家 a 的目录 → bind 成 /box（main.py、model.bin 直接放）
  ├── b/
  ├── judge/  judge.py + rpc_client.py + languages.py
  └── logs/   可写，放 stderr
```

**这顺带解决了 `model.bin` 的全部问题。** `规格-model.bin提交.md` §一的三个硬阻塞
（二次方缓冲、64 MiB 上限、只接受字符串）**一条都不用修**——文件不走 RPC 也不走 HTTP。
实测 64 MiB 从 box 读进 Python 只要 41 ms。

**Server 怎么把文件送过去**：**1) 共享文件系统**（同机；9p 慢 4 倍但只影响一次写盘），
2) `/work` 带 `filesUrl` 驱动自取（可跨机；多一个静态端点），
3) `/work` 内联 base64（**171 MiB 信封**，三个硬阻塞的根源，**应废弃**）。

`/work` 的响应形状（§1.4 说长轮询不改，改的是 payload）：

```json
{
  "evaluationId": "42", "key": "...", "entry": "judge.py",
  "packDir": "/mnt/c/.../problems/gomoku",
  "players": [{"side": "a", "language": "cpp",
               "sourceRef": "/mnt/c/.../abc.py", "modelRef": "/mnt/c/.../model.bin"}],
  "killLimits": {"playerMemMb": 512, "judgeMemMb": 64,
                 "playerCpuMs": 10000, "playerWallMs": 30000},
  "maxPlayers": 2
}
```

`files` 从「内容」变成「引用」：Server 侧 `resolve_files` 变简单（不用读内容，只算路径），
判题机侧多读一次文件。**净收益：64 MiB 不过网络。**

### 3.6 失败分类

现有八种 kind 保留，`--meta` 让三种更准：

| 现在 | isolate 之后 |
|---|---|
| `wall_killed` | 驱动计时器（不变）+ **每玩家独立 `--wall-time`** |
| `mem_killed` | **每 box 独立 `cg-oom-killed`**——比现在准（现在一个评测一个 cgroup） |
| `judge_crashed` / `no_outcome` / `bad_outcome` / `insufficient_memory` / `key_duplicate` | 不变 |
| `internal_error` | **新增来源：isolate `status:XX`** |

新增的是 `internal_error` 的一个来源：isolate 自己失败（box 不存在、归别人、cleanup 时 busy），
判据见 §3.4 的退出码表（2 = 执行层，0/1 = 玩家的结果）。

---

## 四、和现有代码的关系

**Server 侧**（`D:\Fatalis\Projects\Heurena\server`）：

| 处置 | 文件 |
|---|---|
| **保留** | `dispatch/record.py`（五原语与执行器无关）、`dispatch/schema.sql`、`versus/advance.py`、`scheduler.py`、`lifecycle.py` |
| **改** | `dispatch/api.py`（信封 §3.5、`killLimits` 拆字段 §3.3）、`versus/api.py` 的 `resolve_files`（读代码 → 算路径）、`core/checkpack.py`（时钟/内存算术）、`core/packs.py`（`playerMemMb`）、`api/app.py` 的 `/work`、`tools/e2e.py` 的假 sandbox |
| **小改** | `problems/*/judge.py`——若驱动封装「编译+运行」则只改 `LIMITS` 语义 |

**执行层**（`D:\Fatalis\Projects\heurena-execution`，只读）：

| 处置 | 文件 |
|---|---|
| **删** | `unisolate/`（整个，7066 行的大头） |
| **重写** | `supervisor.py` / `evaluation.py` / `handlers.py`（变成驱动：box 分配 + 起 judge + 六个 op） |
| **保留** | **`rpc_client.py`**（judge 接口不变，§3.1——**迁移里最省事的一条**）、`judge_process.py`、`server.py`（起 judge、长轮询都不变） |
| **改** | `budget.py`（内存账从「一个评测」变「两个 box」）、`languages.py`（编译命令从 runner 变直接 g++）、`validate.py`（接受「引用」）、`verdict.py`（判据从 cgroup 文件变 `--meta`）、`watchdog.py`（守 cgroup 树 → 守 box） |

---

## 五、迁移路径

**能不停服。** 四步，每步可回滚：

- **阶段 0（不动生产）**：① 修 `totalMemoryMb` 两义性——加可选 `admissionMemMb`
  （缺省 = `totalMemoryMb`）。**和 isolate 无关，纯 Server 改动**，
  `设计-评测资源调配.md` 方案 A 已写好，**先做它**。② 写驱动，只接测试 token，
  只跑 `tools/e2e.py` 造的假任务。
- **阶段 1（并行）**：旧 sandbox（生产 token）+ 新驱动（测试 token）都在 `sandboxes` 表里。
  生产任务先被旧 sandbox 抢走（FIFO），**新驱动接不到**。要让它接，改 `claim` 排序或给它
  单独的题——**这就是灰度开关**。
- **阶段 2（切题包）**：一次切一道。Server 按题派发，`records` 表不认识执行器，
  两道题各走一套同时跑没问题。
- **阶段 3（删旧）**：生产全切后删 `unisolate/` 和旧服务。这次要重启，但那时它已没流量，
  **不算停服**。

**必须保留（不能改）**：题包格式（`meta.json`/`judge.py`/`statement.md`/`view.js`，
用户写的东西）、judge 的六个 RPC op（两个题包不改）、前端契约
（`server-接口契约.md`，前端独立工程）、`records` 状态机（与执行器无关）、
HTTP 长轮询（约束没变）。

**停服窗口：零。** 每步都是「加一个东西」或「改一个默认值」。

---

## 六、风险

| # | 风险 | 依据 | 缓解 |
|---|---|---|---|
| 1 | **setuid root 攻击面** | isolate 是 setuid C 程序，一个漏洞就是提权 | 已知代价。**但驱动本身不必 root**——实测 `isolate` 组用户就能用全部功能 |
| 2 | **box 泄漏** | 实测四条（§3.2） | SIGTERM handler；启动清号段；cleanup 失败重试；**固定用户运行** |
| 3 | **编译污染运行的内存读数** | 实测（§3.3）：`cg-mem` 和 `cg-oom-killed` 都残留 | 两阶段间 `--init`；用 `max-rss` 上报 |
| 4 | **退出码 2 的含义** | 实测：box 不存在、归别人、cleanup busy 都是 2 | 2 = 执行层 bug，1 = 玩家的结果 |
| 5 | **`--dir` 的六个坑** | 实测（§3.4） | 写进驱动注释，不靠记忆 |
| 6 | **WSL 长时间稳定性** | spike §五「未测」 | 阶段 1 并行跑就是在测它 |
| 7 | ~~`--processes=1` 对 Python 的影响~~ | spike §五「未测」 | **实测通过**，spike 的担心不成立 |
| 8 | **两个 judge 要改** | §3.4 | **驱动封装「编译+运行」，judge 不改**——优先做这个 |
| 9 | **`admissionMb` 设小会超卖** | `设计-评测资源调配.md` 方案 A | 加 `checkpack` 规则 |

---

## 七、没定的

| # | 问题 | 什么时候需要 |
|---|---|---|
| 1 | **驱动和 Server 是否同机** | 同机 → §3.5 方案 1；跨机 → 方案 2 |
| 2 | **judge 的内存要不要限制** | judge 在沙箱外，**现在没有任何限制**，一个坏 judge 能吃光 WSL 内存 |
| 3 | **一个评测的 box 数** | 现在 2；将来 N 人题要 N 个 |
| 4 | **编译产物跨局缓存** | `设计-评测资源调配.md` §五建议不做。box 持久让它**变得可能**（一个 box 编译一次跑十局），但键的设计难 |
| 5 | **`--meta` 的 `message` 给不给用户看** | 它含 g++ 的错误输出，可能有用 |
| 6 | **`model.bin` 配额清理的判据**（`规格-model.bin提交.md` §3.6） | 文件不再在库里，清理变「删文件」——更容易，判据不变 |

---

## 附：实测记录（2026-11-25，WSL Ubuntu-24.04，isolate 2.7）

**box 与目录**：box 目录归 root、`drwx------`（非 root 写不进）；玩家能覆盖宿主写进去的文件；
绑外部目录作 `box=` 可行（只读、cwd 仍是 `/box`、写被拒）；宿主写的文件和子目录 **cleanup 能清掉**；
box 归**创建者**（root 建的别的用户跑不了）；`--cleanup` 遇到残留玩家**退出 2 + cgroup busy**，
杀掉残留后再 cleanup 一次才收掉；驱动 SIGKILL 后玩家**还活着**；玩家 cgroup 在
`/isolate.slice/isolate.service/box-<id>`，**不在 `heurena-sandbox.service` 里**。

**限额与 meta**：`--processes=1` 下 Python 正常；编译（`--processes=128`）通过；
只读运行写被拒；`cg-mem` 会被编译的 page cache 抬高（169 MB vs `max-rss` 7 MB），
**`cg-oom-killed` 也会跨 `--run` 残留**，两次之间 `--init` 清掉且不动外部目录；
退出码 0/1/2 = 正常 / 玩家的结果 / isolate 自己出错；64 MiB 从 box 读 41 ms。

**性能与身份**：两个 box 交互 **0.27 ms/对往返**（unisolate 4.24 ms）；4 个 box 并发全通过
（各 180 MB，1.65 s wall）；`--init`/`--cleanup` 0.85/0.55 ms；非 root（`isolate` 组）
`--cg` / `--cg-mem` 强制 / `--processes=128` 全可用；box id 上限 65535。
