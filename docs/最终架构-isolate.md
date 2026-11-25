# 最终架构：isolate 评测系统

> 2026-11-25。**设计，不是实现。**
>
> 这份整合两份调研（`调研-isolate最佳实践.md` 读 CMS 源码；
> `架构-isolate评测系统.md` 做整体设计），并**用实测推翻了其中三处结论**。
> 每处推翻都标「**推翻**」并给出复现脚本。
>
> 实测脚本在 `server/tools/dev/verify_*.sh`，全部在 WSL 上跑，
> 跑完都 `--cleanup` 了。本机是 Ubuntu 24.04.5 / isolate 2.7 / cgroup v2。

---

## 零、一句话

**把 `unisolate`（7066 行手搓隔离）换成 isolate（setuid C 程序），
`heurena-sandbox` 从「自己实现沙箱」退化成「管 box + 转发 RPC」的薄驱动，
judge 和两个题包一行不改。**

顺带消掉 `model.bin` 的全部四个硬阻塞——因为文件不再走 RPC。

---

## 一、三处推翻

这三条是两份报告都没测对的地方，且都影响架构。

### 推翻 1：box 目录不是 root 的（决定了文件怎么进）

`架构-isolate评测系统.md` §3.5 写「box 目录归 root、`drwx------`、非 root 写不进，
所以驱动要 bind mount 外部目录」。**这是在 root 下量的——root 建的 box 当然归 root。**

实测（`verify_heurena_user.sh`）：

```
$ setpriv --reuid=heurena ... isolate --box-id=910 --cg --init
/var/lib/isolate/910
box root perms: 755 root:root
box dir perms : 700 heurena:heurena      ← 服务账号的 box 归服务账号
write by heurena: OK   (644 heurena:heurena)
```

**服务账号写自己的 box 目录没问题。**

**但结论「bind mount」仍然对，理由不是权限，是 `--init` 会清空 box 目录**
（`verify_init_between_phases.sh`）：

```
run1 (200MB): cg-mem=209356 KB
--init done; box dir exists: YES
hog.py survives --init: NO          ← 目录在，内容没了
```

而两阶段之间**必须**插一次 `--init`（见推翻 2）。所以编译产物不能放在 box 目录里
——`--init` 会把它删掉。**只能放外部绑定的目录。**

| 做法 | 能编译 | 能保留产物过 `--init` | 权限要求 |
|---|---|---|---|
| 写 box 目录 | ✅ | ❌ **`--init` 清空** | `700 heurena` |
| bind mount 外部目录 | ✅ | ✅ | **外部目录要 0777** |

bind mount 的代价：写入者是 **box uid（1000xx）**，不是 `heurena`，所以外部目录必须
`0777`，产物属主是 box uid。实测 `0755 heurena:heurena` 的目录会 `Permission denied`
（`verify_file_delivery.sh`）。

**所以：`$EV/` 由驱动建 `0700`，每个玩家子目录 `0777`，运行时挂成 `/box` 只读。**

### 推翻 2：`--init` 确实清 `cg-mem` 和 `cg-oom-killed`，但要付上面那个代价

`架构-isolate评测系统.md` §3.4 这条是对的，我补了证据（`verify_init_between_phases.sh`）：

```
run1 (200MB): cg-mem=209356 KB
--init
run2 (10MB) : cg-mem=14552 KB      ← 重置了（不重置会是 209356）
oom run : oom=1 status=SG
--init
healthy run: oom='' status='' exit=0   ← 清了
```

**`cg-mem` 是 box 生命周期的累计峰值，写 `memory.peak` 清不掉**（`verify_python_and_peak.sh`：
两个独立 cgroup 都试了，写入返回 0，值纹丝不动）。**唯一的重置手段就是 `--init`。**

### 推翻 3：`--processes` 数线程，而题包的 `procLimit: 8` 今天就已经挡死 numpy

`调研-isolate最佳实践.md` 说 `--processes` 是 `RLIMIT_NPROC`——对的，
但没说它数线程。`verify_threads_budget.sh` + `verify_pids_threads.sh`：

```
pids.max=8, 手动开线程:  threads created: 7 of 12 asked
                          pids.current: 8
pids.max=32, import numpy: numpy OK;  pids.current after numpy = 18
```

**cgroup 的 `pids.max` 和 `RLIMIT_NPROC` 都数线程。** OpenBLAS 按核数（18）开线程，
所以 `procLimit: 8` 下 numpy 起不来。

**这不是 isolate 引入的**——`unisolate` 用 cgroup `pids.max`（`cgroup.py:304`），
题包声明 `procLimit: 8`，**今天生产里 numpy 就 import 不了**。
这条已经记在台账 M2 的补充里（`docs/决议台账.md:295`），两个题面也写了。

isolate 只是让同一个事实更容易看见。**架构上不需要为它做任何新决定**，
但 `model.bin` 的动机（神经网络提交）要清楚：它卡在 `procLimit`，不卡在 isolate。

**可选缓解**（不是决定）：驱动侧给玩家环境加
`OPENBLAS_NUM_THREADS=1`、`OMP_NUM_THREADS=1`。实测能让 numpy 在 `--processes=1` 下跑
（`verify_numpy_under_isolate.sh`），且**不改变浮点结果**
（1 线程和 18 线程的 matmul 和都是 `54005824.257755615`，`verify_threads_budget.sh`）。
代价是 numpy 单线程，慢 17 倍 CPU（1.622 s vs 0.096 s 换 1.2 倍墙钟）。
**在 CPU 预算下多线程本来就是亏的，选手自己会算出来。**

---

## 二、两条新证据（两份报告都没有）

### 2.1 `--time` 数线程的 CPU，没有逃逸通道

如果线程的 CPU 不算进预算，放开 `--processes` 就等于让选手买 18 倍算力。实测
（`verify_threads_budget.sh`）：

```
1 个线程烧 3 s, --time=1: time=1.095 status=TO
4 个线程各烧 3 s, --time=1: time=1.091 status=TO
```

4 个线程共 12 秒工作量，仍然在 1.09 s 被杀。**线程的 CPU 计入 `--time`。**

同理 `--time` 数 fork 出来的子进程（`verify_init_between_phases.sh`：
子进程烧 3 s，`--time=1` 在 1.100 s 杀掉）。**所以 `--processes>1` 不破坏 CPU 预算。**

这条**推翻**了「运行期必须 `--processes=1`」的建议——可以放开到 8，
和题包现在的 `procLimit` 对齐，numpy 的问题也就顺带解决了。

### 2.2 `heurena` 已经在 `isolate` 组里

`架构-isolate评测系统.md` 和 `调研` 都说「部署清单里必须加 `isolate` 组」。
**本机已经加好了**：

```
4754 root:isolate  /usr/bin/isolate
isolate:x:108:heurena,rcprobe,cprobe
```

`heurena` 能执行 isolate、能 `--init`、能用 `--cg` 和 `--cg-mem`。
**这条不是待办，是既成事实**——但换机器时要检查。

---

## 三、最终架构

```
Server（不需要 root，不变）
  ├── versus/  匹配、rating、提交
  ├── dispatch/ 派发、收回、结算          ← 状态机不变，信封变
  └── core/    题包、数据库
        │ ① HTTP 长轮询（不变）
        ▼
heurena-eval（isolate 组的普通用户）      ← 新的：评测驱动
  ├── 轮询 /api/sandbox/work
  ├── 为每个玩家分配 box id、建 $EV
  ├── 起 judge（沙箱外，普通用户）
  └── 每个 RPC 请求 = 一次或两次 isolate --run
        │ ② unix socket（RPC 词汇不变）
        ▼
judge.py（沙箱外，受信，代码不变）
  └── rpc_client.Sandbox → spawn/write/read_line/kill/wait/finish
        │ ③ isolate --run，stdin/stdout 继承
        ▼
isolate（setuid root）→ 玩家进程（uid 1000xx，cgroup 限额）
```

**三个信任边界**，和现在一样，只是最里面那层从 unisolate 换成 isolate。

### 3.1 judge 跑在哪：沙箱外，由独立驱动居中（选项 C）

**这不是新决定**——台账 S3 原文就是「Judge 裸跑（沙箱外，受信）」。
`evaluation.py:213` 的注释也写着 judge 的 pid 进 cgroup 只是为了限预算，不是隔离。

架构文档说「选项 A（judge 在 Server 侧）不行，因为 judge 阻塞读写会卡死单事件循环」
——这个判据是对的，但**它论证的是「judge 不能进 Server 进程」，不是「judge 不能进沙箱」**。
judge 本来就不在沙箱里，这条选择题不存在。

**驱动取代 `heurena-sandbox` 的监督者角色，但薄得多**：它不再实现隔离，
只做四件事——轮询、分配 box、起 judge、转发 RPC。

### 3.2 一个评测几个 box：**每个玩家一个**

`--run` 一次只能跑一个程序（第二个报 `This box is currently in use`）。
两个玩家 = 两个 box id，各自一套 `--cg-mem`/`--processes`/`--time`。
**judge 不占 box**——它在沙箱外。

| | 现在 | isolate 之后 |
|---|---|---|
| 内存额度 | 一个 cgroup 一个 `totalMemoryMb` | **每 box 一个 `--cg-mem`** |
| CPU 额度 | 一个 cgroup `cpu.max` + `cpu.stat` | **每 box 一个 `--time`（累计）** |
| 进程数 | `pids.max`（一个评测共享） | **每 box 一个 `--processes`** |
| judge 的资源 | 和玩家共享 cgroup | **完全不受限** |

### 3.3 内存：`totalMemoryMb` 拆成 `playerMemMb`

这条是架构文档最值得采纳的决定，我同意。

`--cg-mem` 是 per box，**「评测总预算」在 isolate 里没有原语**。
现在的 `totalMemoryMb: 1152` 同时在干两件不相干的事：

- **cgroup 天花板**：两个玩家 + judge 要装得下 → 1152
- **admission 预留**：决定同时放几场 → 实测 p95 只要 147

**差 7.8 倍**（`设计-评测资源调配.md` R1）。第三道题就会「5 槽位 / 6 需求」永久降速。

用户定的「每人 512 MB」直接对上：

```json
// meta.json
"playerMemMb": 512,
"judgeMemMb": 64          // 可选，缺省 0 = 不预留
```

`playerMemMb` → 每个 box 的 `--cg-mem`（单位 KB，×1024）。
`playerMemMb + judgeMemMb` → admission 预留。

**admission 预留和实际限额分开**，这是这次唯一必须动的 Server 字段。

### 3.4 编译/运行两阶段：同一个 box 的两次 `--run`，中间一次 `--init`

```bash
# 编译：可写、大内存、多进程
isolate --box-id=N --cg --processes=64 --cg-mem=4194304 --time=20 --wall-time=40 \
        --run -E PATH=/usr/bin:/bin --dir=box= --dir=box=$EV/pA:rw -- \
        /usr/bin/g++ -O2 -std=c++17 /box/main.cpp -o /box/prog

# 清 cg-mem 和 cg-oom-killed（实测必要）。不动 $EV/pA。
isolate --box-id=N --cg --init

# 运行：只读、进程数=题包 procLimit、小内存
isolate --box-id=N --cg --processes=8 --cg-mem=524288 --time=5 --wall-time=10 \
        --run --meta=$EV/pA/meta.txt --dir=box= --dir=box=$EV/pA -- /box/prog
```

**为什么要 `--init`**：不插的话，编译阶段的 `cg-mem` 峰值（g++ 40–291 MB）
会算进运行阶段，**玩家的正常对局会被误判成 OOM**。而且 `cg-oom-killed`
标记本身也会残留——第一次 OOM 之后，第二次健康的 `--run` 仍然带着这个字段。

**`--processes` 给 8 而不是 1**：和题包 `procLimit` 对齐，numpy 才能起线程
（推翻 3）。`--time` 数线程 CPU（2.1），所以放开不破坏预算。

**编译失败与运行失败怎么分**：isolate 分不出来（`verify` 和 `调研` §4.6 都确认，
两者都是 `status:RE` + 不同的 `exitcode`）。**靠流程分**：
编译那次 `--run` 的结果只代表编译器，**即使 `exitcode==0` 也要检查产物存在**，
确认后才发第二次 `--run`。

现有 `runner.py` 的 `exit 2` 不变量可以整个删掉——它存在的理由（编译和运行共用一个进程）
在两次 `--run` 下不存在了。**这是真正的简化。**

但 judge 那边看不到这个变化：驱动把「编译+运行」封装成一次 `spawn`（对 judge 透明），
两个题包一行不改。

### 3.5 文件怎么进：bind mount `$EV`，不走 RPC

```
$EV/                驱动建，0700
  ├── a/            0777  ← bind 成 /box，放 main.py、model.bin
  ├── b/            0777
  ├── judge/        0700  ← judge.py + rpc_client.py + languages.py
  └── meta/         0700  ← meta.txt
```

`model.bin` 直接 `cp` 进 `$EV/a/`，**不走 HTTP、不走 RPC**。
`调研` §六实测：64 MiB 写进 box 目录 120 ms，从 box 读 41 ms。
`rpc.py` 的二次方缓冲、64 MiB 信封上限、`validate.py` 只接受 str——
**四个硬阻塞一条都不用修。**

**Server 怎么把文件送过去**：同机就共享文件系统（`/work` 带路径而不是内容），
跨机就加一个静态端点让驱动自取。**`/work` 的内联 base64 应该废弃**——
它是 171 MiB 信封的根源。

### 3.6 box id 管理

| 问题 | 答案 |
|---|---|
| 谁分配 | **驱动**（平台代码），不是 judge |
| 号段 | 固定 **1000–1999**，只清这个号段 |
| 上限 | 65535（`/etc/subuid` 的 `isolate:100000:65536`） |
| 泄漏 | SIGTERM handler 先 cleanup；启动时扫号段；cleanup 失败重试 |
| 运行用户 | **固定一个用户**，中途换会导致所有旧 box 不可用 |

**`--init` 前永远先 `--cleanup`**（CMS 的做法，`Sandbox.py:304-309`）。
一个 box 的 `--cleanup` 撞上残留进程会返回 exit 2 并留下非空 cgroup；
cleanup 本身会杀掉残留进程，所以**重试一次通常就成功**（调研实测 3/3）。

### 3.7 驱动不再需要 root（这条是迁移的净收益）

现在的 `heurena-sandbox` **强制 root**：`_preflight.py:46` 直接
`raise PreflightError("must run as root")`，因为 `unisolate` 要自己建 cgroup 并
`enable_controllers`（`cgroup.py:67` 的报错 hint 写着「unisolate needs root」）。
生产服务确实是 root（`MainPID` 属主 root，`User=` 为空）。

换成 isolate 之后，**唯一需要 root 的是 isolate 自己**（setuid）。
实测（`verify_heurena_user.sh`）：`heurena` 这个普通用户能 `--init`、能用 `--cg`、
`--cg-mem` 能强制、`--processes=128` 可用。

**收益不只是「少一个 root 进程」**：驱动失去 root 之后，即使驱动有洞，
攻击面也只剩 isolate 那一个 setuid 二进制。

**代价**：非 root 驱动**写不了 `/sys/fs/cgroup`**（`system.slice/heurena-sandbox.service`
是 `root:root 0755`）。这直接影响 §3.8 的 judge 限额怎么实现。

---

## 四、现在后端有哪些不好的地方

用户要求「不妨大胆一点」。以下每条都有依据，不是口味问题。

### 4.1 `totalMemoryMb` 一个字段干两件事，差 7.8 倍（**最严重**）

已述 §3.3。**这不是 isolate 的错，现在就存在**，而换执行层是唯一一次
能不流血修它的时机。修法：加 `playerMemMb` + 可选 `judgeMemMb`，
`totalMemoryMb` 保留但只给 admission 用（或直接删）。

### 4.2 `records.files` 存 `{"submissionId": N}` 是对的，但它的形状是为信封设计的

L63 把 `files` 从存代码改成存 id，**理由仍然成立**（旧做法一行 131 KB，
47 ms 里 37 ms 只为算 hash）。问题在 `resolve_files` 返回 `dict[str, str]`——
**它把代码内容读进内存**，因为 HTTP 信封要装下它。

换成 isolate 后文件不过信封，`resolve_files` 应该退化成「id → 路径」。
**这是形状问题，不是设计问题**：L63 的意图（不重复存、不重复算 hash）要保留。

### 4.3 `totalMemoryMb` 之外，`estimatedDurationMs` 的语义也在漂

`checkpack.py:327` 用 `2 × estimatedDurationMs` 算评测墙钟，
`dispatch/api.py:157` 算 `deadline_at`，judge 自己还有一份 `LIMITS.wallMs`。
**三层时钟，checkpack 只检查了两层。**

isolate 之后变成四层（每个玩家一个独立 `--wall-time`）。
建议：`killLimits` 里明确分 `playerCpuMs` / `playerWallMs` / `evaluationWallMs`，
checkpack 检查 `evaluationWallMs > 2 × playerWallMs`。

### 4.4 `dispatch/api.py:176` 玩家文件覆盖题包文件（Z1，未修）

```python
files = {**pack_files, **player_files}    # 同名时玩家赢
```

今天不可利用，因为玩家只有一个固定文件名、题包禁止占用它——**保护是偶然的**。
zip 或 `model.bin` 之后玩家可以提交叫 `judge.py` 的文件，**以 root 运行、
在沙箱外、握着 RPC socket**。这条在台账里是 Z1，**没修**。

**isolate 迁移必须顺手修它**：`files = {**player_files, **pack_files}`
（题包赢），或解压时一张保留名清单。

### 4.5 HTTP 长轮询是对的，别改

WSL 没有对外地址，长轮询是唯一可行的形状，而且它兼作存活证明（S34）。
**要改的是 payload，不是机制。**

### 4.6 派发状态机的五个原语和三条不变量，与执行器无关，一字不改

`dispatch/record.py` 的 `key` 唯一、`WHERE key=? AND state='dispatched'` 的原子性、
重派复用同一行——**这是现有设计里最值得保留的部分**。
换 isolate 最容易犯的错是顺手重写它。`grep versus dispatch/` 零命中，边界很好。

### 4.7 `heurena-sandbox` 作为独立服务还有必要吗：有，但更薄了

它现在是 143 单测 + 19 攻击 + 8 场景 + 4 压力的独立服务。
换成 isolate 之后，**隔离由 isolate 负责，它只负责调度和协议**。
独立服务仍然值得保留（换执行器不影响 judge、可以单独重启），
但代码量应该大幅下降——**`unisolate/` 整个删掉**。

---

## 五、迁移路径（不停服）

| 阶段 | 做什么 | 风险 |
|---|---|---|
| **0** | 加 `playerMemMb`/`judgeMemMb`，`totalMemoryMb` 降级为 admission。**纯 Server 改动，和 isolate 无关** | 低，可回滚 |
| **1** | 写驱动，只接测试 token，跑 `tools/e2e.py` 的假任务 | 无生产影响 |
| **2** | 按题灰度：一次切一道，`records` 不认识执行器 | 单题回滚 |
| **3** | 删 `unisolate/` 和旧服务 | 那时已无流量 |

**阶段 0 必须先做**，而且它单独就有价值——`totalMemoryMb` 的两义性是现存问题。

---

## 六、已定的四条（用户 2026-11-25 拍板）

### 6.1 judge 的内存：**限，超额记平台错误**

**先更正一处事实。** `架构-isolate评测系统.md` §七.2 说「judge 在沙箱外，
现在完全没有限制」。**今天不成立**：judge 的 pid 在 `EV/judge/cgroup.procs`
（`evaluation.py:245`），是 `EV` 的子 cgroup；而 `EV` 有 `memory.max`
（`evaluation.py:154`）。cgroup v2 的限额**向下继承**——实测
（`verify_cgroup_hierarchy.sh`）：父 64 MB、子不设限，子 cgroup 里分配 200 MB
被 OOM 杀，`memory.events` 记 `oom_kill 1`。

**但新架构里这句话会变成真的**：judge 跑在 isolate 之外，没有任何 box 的 cgroup 管它。

**决定**：给 judge 一个明确的内存上限；**超了记 `internal_error`，这条记录重派，
不算选手输**。

**怎么实现，取决于驱动是不是 root**（§3.7）：

| 驱动身份 | 做法 | 代价 |
|---|---|---|
| **非 root**（推荐，§3.7） | judge 也进 isolate 的一个 box：`--processes=16 --cg-mem=judgeMemMb`，**不挂任何玩家目录** | 每个评测多一个 box；judge 的 pid 也归 isolate 管 |
| root | 建 `EV/judge` 的 cgroup，写 `memory.max` | 留住了 root，违背 §3.7 |

**注意 `--processes` 不能是 1**：judge 可能要 fork 子进程（`subprocess` 跑外部工具）。
给它 16 是余量，不是精确值。

**判据要能区分「judge 被 OOM 杀」和「judge 自己崩了」**：
`--meta` 里 `cg-oom-killed:1` → `internal_error`；没有这个字段 → `judge_crashed`。
**两者都不算选手的错**，区别只在日志和是否重派。

### 6.2 numpy：**强制单线程**

驱动给玩家环境加 `OPENBLAS_NUM_THREADS=1`、`OMP_NUM_THREADS=1`、`MKL_NUM_THREADS=1`，
`--processes` 给 8（和题包 `procLimit` 对齐）。

实测支撑（`verify_numpy_under_isolate.sh` / `verify_threads_budget.sh`）：

- `--processes=1` 下加 `OPENBLAS_NUM_THREADS=1`，numpy 2.5.5 正常，matmul 跑通
- **浮点结果不变**：1 线程和 18 线程的 matmul 和都是 `54005824.257755615`
- 18 线程花 **1.622 s CPU**，1 线程花 **0.096 s**，墙钟只快 1.2 倍
  （0.143 → 0.119 s）——**在累计 CPU 预算下是纯亏**

这条同时解决「`procLimit: 8` 挡死 numpy」这个现存问题。
**题面的警告可以删了**，但要保留一句「BLAS 被强制单线程」。

**留给选手的并行通道**：`--processes=8` 允许 fork 到 8 个进程。
想并行就自己 fork，CPU 总量仍然由 `--time` 卡住（§2.1 实测线程 CPU 计入）。

### 6.3 Z1（玩家文件覆盖题包文件）：**并入 isolate 迁移**

不在现在单独修。**后果要说清楚**：从现在到迁移完成之间，这个洞靠
「玩家只有一个固定文件名 `player_a.<后缀>`、题包禁止占用它」这个**偶然条件**挡着
（`packs.py:38-39`）。一旦上 `model.bin` 或 zip 上传，这个条件就没了。

**迁移时必须做**，而且不只改合并顺序：

```python
files = {**player_files, **pack_files}   # 题包赢 —— 一行
```

还要一张**保留名清单**（解压时拒绝 `judge.py`、`rpc_client.py`、`languages.py`、
`heurena.json`）。只改合并顺序不够——玩家仍可以起名叫 `renju.py`，
而题包的 `judge.py` 会 `import renju`（被 import 的文件走 `sys.path`，
不经过 `files` 合并）。

### 6.4 迁移：**全部合并成一次重构**

阶段 0（拆 `totalMemoryMb`）不单独上线，和执行层迁移一起做。

**这个选择的代价，要记在案**：

- 一次部署同时改两件事——**内存字段语义** 和 **执行层实现**。出问题时，
  定位要多花一步才能分清是哪边。
- `totalMemoryMb` 的 7.8 倍超售会多存在一段时间。它现在的表现不是报错，
  是**加第三道题时每场等一轮冷却**——如果近期不加题，代价接近零。
- 题包格式要改（`totalMemoryMb` → `playerMemMb` + 可选 `judgeMemMb`），
  两个现有题包跟着改，`checkpack` 的算术跟着改。

**建议在合并的重构里，把阶段 0 放在提交序列的最前面**（第一个 commit），
这样它仍然可以单独回滚——「一次上线」不等于「一个 commit」。

---

## 七、其余三条，按默认处理

| # | 问题 | 处理 |
|---|---|---|
| 1 | 驱动和 Server 同机吗 | **同机**。WSL 单机部署，跨机要多一个静态端点，没有收益 |
| 5 | 编译产物跨局缓存 | **不做**。键的设计比省下的 20 ms 复杂得多 |
| 6 | `model.bin` 清理判据 | 文件不再在库里，清理变「删文件」，判据不变（`is_active=0` 且没有在途记录引用） |

`--meta` 的 `message` **给选手看**，但**剥掉 `/var/lib/isolate/<id>` 这类路径**再给
——它会暴露 box 编号，而用户明确要求过不暴露内核/内部信息。

---

## 八、一份逐条对照：两份报告的结论，哪些采纳、哪些推翻

| 来源 | 结论 | 处置 |
|---|---|---|
| 架构 §零.1 | judge 在沙箱外，独立驱动居中（选项 C） | ✅ **采纳**（但理由要改：S3 本来就这么定） |
| 架构 §零.2 | 不写 box 目录，bind mount 外部目录 | ✅ **采纳结论，推翻理由**（§一.1） |
| 架构 §零.3 | `totalMemoryMb` 拆成 `playerMemMb` + `judgeMemMb` | ✅ **采纳**，最该做的一条 |
| 架构 §3.4 | 两阶段间插 `--init` 清 cg-mem/oom | ✅ **采纳**，我补了复现（§一.2） |
| 架构 §3.4 | 运行期 `--processes=1` | ❌ **推翻**：numpy 起不来，且 `--time` 数线程 CPU 所以没必要（§2.1） |
| 架构 §3.5 | 「box 目录归 root，非 root 写不进」 | ❌ **推翻**：`700 heurena:heurena`（§一.1） |
| 架构 §3.2 | box 泄漏四条、固定用户、cleanup 重试 | ✅ **采纳**，和调研一致 |
| 架构 §五 | 不停服四阶段迁移 | ✅ **采纳** |
| 调研 §零.1 | 只读 `--meta`，不解析 stderr | ✅ **采纳**。正常退出**没有 `status` 字段** |
| 调研 §零.2 | `--init` 前永远先 `--cleanup` | ✅ **采纳** |
| 调研 §零.3 | 编译和运行同一个 box 的两次 `--run` | ✅ **采纳** |
| 调研 §4.6 | 编译失败 vs 运行失败靠「检查产物存在」 | ✅ **采纳**，这替代了 `exit 2` 不变量 |
| 调研 §五 | 服务账号必须加 `isolate` 组 | ⚠️ **本机已加**，换机器要检查（§2.2） |
| 调研 §六 | 两个 box 交互 0.27 ms/对往返 | ✅ 实测一致，比 unisolate 的 4.24 ms 快 |
| 两份都提 | `--processes` 只数进程 | ❌ **推翻**：数线程，`procLimit: 8` 今天就挡死 numpy（§一.3） |
| 架构 §七.2 | 「judge 在沙箱外，现在完全没限制」 | ❌ **今天不成立**：judge 在 `EV/judge`，受 `EV` 的 `memory.max` 管。**新架构里会成立**（§6.1） |
| 架构 §零 | 「驱动不需要 root」 | ⚠️ **比它说的更进一步**：现在是**强制 root**（`_preflight.py:46`），换 isolate 后才不需要（§3.7） |

---

## 附：本次实测脚本

全部在 `server/tools/dev/`，跑完都清干净了。

| 脚本 | 验了什么 |
|---|---|
| `verify_cgmem_shared_box.sh` | `cg-mem` 跨 `--run` 不重置；`memory.max` 每次重写 |
| `verify_cgmem_reset.sh` | `memory.peak` 写不回去；换新 box 能拿干净数字 |
| `verify_python_and_peak.sh` | Python 在 `--processes=1` 下正常；numpy 不行；`memory.peak` 两个 cgroup 都写不回 |
| `verify_numpy_under_isolate.sh` | `OPENBLAS_NUM_THREADS=1` 让 numpy 在 `--processes=1` 下跑 |
| `verify_heurena_user.sh` | 服务账号能执行 isolate、能 init、box 归自己；`/root` 路径挂不上是路径问题 |
| `verify_file_delivery.sh` | 直接写 box 目录 ✅；bind mount 需要 `0777`（写入者是 box uid） |
| `verify_file_delivery2.sh` | 两条路都能编译+运行；只读挂载写不进 |
| `verify_init_between_phases.sh` | `--init` 清空 box 目录、清 cg-mem、清 cg-oom-killed、不动外部目录；`--time` 数子进程 CPU |
| `verify_pids_numpy.sh` / `verify_pids_numpy2.sh` / `verify_pids_threads.sh` | `pids.max` 和 `RLIMIT_NPROC` 都数线程；`pids.max=8` 下 numpy 崩 |
| `verify_threads_budget.sh` | `--time` 数线程 CPU；线程数不改变浮点结果；18 线程慢 17 倍 CPU |
| `verify_cgroup_hierarchy.sh` | cgroup v2 限额向下继承：父 64 MB、子不设限，子 cgroup 里分配 200 MB 仍被 OOM 杀 |