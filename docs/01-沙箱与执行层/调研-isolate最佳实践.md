# 调研：isolate 的生产最佳实践

> 2026-11-25。读源码 + WSL 实测。**出处**：**[实测]** = 我跑的；
> **[源码]** = `ioi/isolate` master（2026-11-24 拉取）；**[CMS]** = `cms-dev/cms` master
> （2026-11-17）。行号对应拉取时的快照。

---

## 零、结论

**三条最重要的最佳实践**

1. **只读 `--meta`，不解析 stderr。** CMS 全程只读 meta（`cms/grading/Sandbox.py:913-947, 399-426`）；isolate 自己也是先写 meta 再决定 stderr 打什么（`isolate.c:357, 372-377`）。**正常退出时 meta 里没有 `status` 字段**（`isolate.1.txt:376`），判成功的写法是「没有 status」而不是「status == OK」——CMS 踩过这个坑（`Sandbox.py:425-426` 注释）。
2. **`--init` 前永远先 `--cleanup`。** CMS 在 `Sandbox.__init__` 就这么做（`Sandbox.py:304-309`），注释原文：*"we might have missed something if a previous worker was interrupted in the middle of an execution, so we issue an idempotent cleanup"*。
3. **编译和运行是同一个 box 的两次 `--run`。** CMS 只做一次 `--init`（`Sandbox.py:1011-1017`），编译时临时挂 `/etc`、放大限额（`steps/compilation.py:98-109`），运行前换回小限额（`steps/evaluation.py:192-213`），产物直接留给运行阶段。**[实测]** 可行，产物在 `--run` 后仍在。

**最危险的一个坑**

> `--cleanup` 遇到「wrapper 被 SIGKILL、里面进程还活着」时返回 **exit 2**，并留下非空 cgroup；紧接着 `--init` **直接失败**，这个 box id 从此不可用，直到残留进程死掉。**[实测，6/6 复现]** 见 §二。

**编译失败 vs 运行失败（D 的最后一条）**

> **isolate 分不出来。** 两者都是 `status:RE` + `exitcode:<n>`，meta 里没有任何字段能区分「g++ 编译失败」和「选手程序跑挂了」。**[实测]**
> **唯一可靠的做法是自己控制流程**：编译那次 `--run` 的结果只代表编译器；**即使 `exitcode==0` 也要检查产物文件存在**；确认后才发第二次 `--run`。`runner.py` 的 `exit 2` 不变量（`heurena-sandbox/src/heurena_sandbox/languages.py:68-82`）思路是对的，但应从「一个进程内部」挪到「两次 `--run` 之间」。见 §四.6。

---

## 一、生产项目怎么用（CMS 为主）

**box id 分配**（`Sandbox.py:222-235`）：一个 worker 一个 shard → 1000 个连续 id，`box_id = (1 + (shard % 64)) * 1000 + box_index`；`[0,1000)` 留给命令行和人工调试。`box_index` 是**任务内序号**（0=编译、1..N=第 N 个进程），CMS 允许一个任务开多个 box：interactive 题型 box 0 给 controller、box 1..N 给 solution（`tasktypes/interactive_keeper.py:94, 133-138`）。**和 Heurena 完全同形**（judge 一盒、玩家各一盒），且 `merge_execution_stats(concurrent=True)` 把内存**相加**、时间**取 max**
（`steps/stats.py:133-138`）——我们的「评测总预算」也该这么拆。

**文件怎么进 box**：CMS **从不用 `--dir` 挂外部文件**，一律写进 box 目录（`Sandbox.py:476-535`），靠默认的 `box=./box:rw` 让沙箱看见（`Batch.py:304-307`）。**[实测]** 对我们同样成立：64 MiB 写进 box 只要 120 ms，沙箱内读它**不占 `cg-mem`**（只 6.4 MB——`memory.peak` 只算匿名页，不含 page cache；issue #185 已关，`cg.c:338`）。**所有权**：box 目录在 init 时 chown 给 box uid（`isolate.c:1070-1071`）；**[实测]** 我们写的文件属主是自己，沙箱内**都能读**（0644）但要写就得 chown。**建议写完统一 chown 给 box uid**，或照 CMS 把 box 目录设 0777（`Sandbox.py:807-811`）。

**编译 vs 运行的两套参数**：

| | 编译 | 运行 | 出处 |
|---|---|---|---|
| `max_processes` | 1000 | 1（多线程题 1000） | `compilation.py:106`、`Sandbox.py:311-321` |
| `timeout` / `wallclock` | 10 s / 2×+1 | 题目时限 / 2×+1 | `compilation.py:107-108`、`evaluation.py:195` |
| `address_space` | 512 MiB | 题目内存 | `compilation.py:109`、`evaluation.py:203-206` |
| `fsize` | — | 1 GiB | `evaluation.py:209` |
| 额外目录 / 环境 | `/etc`（+ghc/mono 按语言） / **`--full-env`** | 无 / 清空 | `compilation.py:99-105` |

CMS 用 `--full-env` 整份继承，但 **[实测]** g++ 只需 `-E PATH=/usr/bin:/bin`，不需要 `HOME`/`TMPDIR`/`/etc`。**目录最小集合**：默认已挂 `bin dev lib lib64 proc tmp usr`（`rules.c:349-357`）；**[实测]** 只靠默认规则 + `-E PATH` 就编译成功，**不挂 `/etc` 也行**，`/tmp` 默认就有且每 box 独立（`tmp:tmp`，`rules.c:356`），**唯一必需的是 `/usr`**（删掉连 g++ 都找不到）。**连 `--dir=box=./box:rw` 都是多余的**（默认规则就是它）。

**清理**（`Sandbox.py:704-748`）：delete 时先用沙箱自己跑一次 `chmod -R 777`——因为 `--run` 以 exit 2 结束时 isolate 会**跳过 chowntree**（`isolate.c:281-283` 的 `if (rc < 2 && cleanup_ownership)`），box 里留下沙箱 uid 的文件；再 `--cleanup`（用 `check_call`——**CMS 不假设 cleanup 一定成功**）；最后 `rmtree`。

**DMOJ**：**[源码]** `dmoj/cptbox/isolate.py` 是它**自己的 ptrace 追踪器**，和 IOI isolate 无关。可抄的是「编译/运行策略差异怎么表达」：编译 tracer 显式 ALLOW `fork/vfork/execve/mkdir/unlink/rename/chmod`（`compiler_isolate.py:26-87`），运行 tracer 不 allow——和 isolate 的 `--processes`/`--dir` 同一思路。

**Judge0**：**[源码]** `judge0/app/jobs/isolate_job.rb:55` 用 `submission.id % 2147483647` 当 box id，无池无上限检查——**[实测]** 我们这里上限 65535，这样写直接 `out of range`。**不要抄。** 正面经验（`:300-302`）：cleanup 后**检查 box 目录是否真的没了**——退出码不可信时，查文件系统是可靠兜底。

---

## 二、box id 的生命周期

**subuid 配额**：**[源码]** `config.c:169-186` 取 `/etc/subuid` 与 `/etc/subgid` 里
**较短的那段**。我们是 `isolate:100000:65536` → **可用 id 0..65535**
（**[实测]** 65535 OK，65536 → `out of range`）。**并发上限 = 65536 个同时存在的 box**，
每 box 独占一个 uid（`isolate.c:1006-1008`），**该 uid 不在 `/etc/passwd` 里**
（**[实测]** `id 100210` → no such user），按 uid 查用户名的审计会失败。
一局 3 个 box、1000 场并发 = 3000 个 id，**配额绰绰有余**。

**幂等性**（全部 **[实测]**）：

| 操作 | 结果 |
|---|---|
| `--init` 已存在的 box | **是，会重置**（先 `do_cleanup`，`isolate.c:1055-1080`）；marker 消失 |
| `--cleanup` 不存在的 box / 连跑两次 / 三个并发 | **都 exit 0**，目录正常消失（`isolate.c:1085-1093`） |
| `--run` 未 init 的 box | **exit 2** `Box not found`（`isolate.c:1145`） |
| `--init` 与 `--run` 并发 | 后者 `This box is currently in use`（`isolate.c:174`） |

**锁的三条硬规则**（**[源码]** `isolate.c:124-219`：每 box 一个 `/run/isolate/locks/<id>`
+ `flock(LOCK_EX|LOCK_NB)`；**[实测]** 确认）：① 一个 box 同时只能一个 `--run`
（`--wait` 可排队）；② **box 归创建它的 uid 所有**（root 建的 box，`heurena` 跑报
`This box belongs to a different user (uid 0)`；反过来 root 可跑别人的，`isolate.c:87-88`）；
③ **`--cg` 与非 `--cg` 不能混**。**部署含义：服务进程必须始终用同一个 unix 用户跑。**

**崩溃状态**：**A. SIGTERM/SIGINT**：**[源码]** `isolate.c:412-431` 把
SIGHUP/SIGINT/SIGQUIT/SIGTERM 设成 `SIGNAL_INTERRUPT`，循环里写 `exitsig` +
`err("SG: Interrupted")` → `box_exit(1)` → **kill 子进程树 + chowntree + 写 meta**；
**[实测]** exit=1，meta 是 `status:SG message:Interrupted exitsig:2 killed:1`。**干净。**
**B. SIGKILL**（worker 崩了 / 被 OOM killer 杀）：信号处理没机会跑。**[实测]** 留下：
沙箱程序**还在跑**（`cgroup.procs` 里有它）、锁被内核释放（`flock -n` 能拿到）、
box 目录和 cgroup 都在、**meta 不完整**。

**坑本身**（**[实测]** 6/6）：

```bash
isolate --box-id=240 --cg --init
isolate --box-id=240 --cg --run -- python3 ./hog.py &   # 占 120 MB，睡 300 s
kill -9 $!                                              # wrapper 死了，程序活着
isolate --box-id=240 --cg --cleanup
→ exit 2: Cannot remove control group .../box-240: Device or resource busy；memory.peak 仍记 130 MB
isolate --box-id=240 --cg --init
→ exit 2: 同样 EBUSY；这个 id 废了
```

**机制**（**[源码]** `cg.c:357-373`）：`cg_write("?cgroup.kill", "1")` 之后**立刻 `rmdir`**，
但 `cgroup.kill` 是异步的，进程还在 dying → EBUSY → `die()`；而 `init()` 第一步就是
`do_cleanup()`（`isolate.c:1062`），撞同一个 EBUSY。**[实测]** cleanup **确实杀掉了残留进程**
（之后 `pgrep` 空），只是报了个假失败；留下的 cgroup 目录**不会自己消失**（+3 s 仍在）。

**恢复流程**（**[实测]**）：① **cleanup 失败就重试**，3/3 次都是**第二次成功**（间隔 50 ms）：
`for i in 1 2 3; do isolate --box-id=$B --cg --cleanup && break; sleep 0.05; done`
② **`--init` 前永远先 `--cleanup`**（CMS 的做法）：在「残留进程已被杀、cgroup 还在」的状态下
`--init` **能成功**（`cg_create` 走 rmdir 空目录，`cg.c:223-227`），`memory.peak` 归零，
后续 `cg-mem` 干净。**只有进程还活着的瞬间 init 才失败**，先 cleanup 正好消除这个窗口。
③ **兜底**：连续 3 次都失败 → **标记该 id 为坏、换一个**并记日志（65536 个 id 够挥霍）。
**正常情况不泄漏**：**[实测]** 正常的 `--run`（哪怕 exit 1 / 超时 / OOM）**都会 chowntree**，
box 完好、下次直接能用；只有 **exit 2 跳过 chowntree**。300 次连续 `--run` 零失败（§六）。
**真正的泄漏来源只有 SIGKILL。**

---

## 三、`--meta` 与失败分类

**各终止模式下的 meta**（全部 **[实测]**）：

| 场景 | `status` | 其它字段 | isolate exit |
|---|---|---|---|
| 正常 exit 0 | **无（不写）** | `exitcode:0` + time/mem | 0 |
| 非零退出 | `RE` | `exitcode:N`, `message:Exited with error status N` | 1 |
| 被信号杀 | `SG` | `exitsig:N` | 1 |
| CPU / 墙钟超时 | `TO` | `killed:1`, `time:<实际>`；墙钟的 message 带 `(wall clock)` | 1 |
| cgroup OOM | `SG` | **`cg-oom-killed:1`**, `exitsig:9` | 1 |
| 我们发 SIGTERM | `SG` | `exitsig:15`, `message:Interrupted` | 1 |
| 沙箱自身错 | `XX` | `message:<原因>` | **2** |
| `--init` 失败 | **不写 meta** | — | 2 |

**`cg-oom-killed` 必须单独判、且判在 `SG` 前面。** **[实测]** OOM 的 meta 是 `SG` + `exitsig:9`，
**和选手自己 `kill -9 $$` 一模一样**，唯一区别是那个字段。CMS 就是这个顺序
（`Sandbox.py:414-420`），注释说「不管杀的是主进程还是子进程，都归因为内存超限」。
**反过来会把 OOM 报成被信号杀。**

**`cg-mem` vs `max-rss`**：`cg-mem` 是 cgroup `memory.peak`（`cg.c:338`），
**整个 cgroup 生命周期**的峰值、含所有进程；`max-rss` 是 `wait4` 的 `ru_maxrss`
（`isolate.c:252`），**单进程**峰值。**[实测]** 单进程 Python 分 80 MB：
`max-rss:92344` / `cg-mem:86296`（0.93）；多进程时 `max-rss` 偏小。
**计费用 `cg-mem`，`max-rss` 只作参考。** 但 `cg-mem` 有个致命细节 ↓

**`cg-mem` 是 box 生命周期的、不是单次 run 的**：**[实测]** 同一 box 连跑三次，
分配 50 / 10 / 200 MB → `cg-mem` 报 55516 / **55516（不下降）** / 209840。
`memory.peak` 是累计峰值、isolate 从不清零；`isolate.1.txt` 自己写明，
**issue #197 仍开着**（提议每次 run 前 write 一下重置，未实现）。
**影响**：编译和运行共用 box 时，运行阶段 `cg-mem` **包含 g++ 的 40 MB**
（**[实测]** g++ -O2 = 40 MB，800 行模板代码 = 140 MB）——玩家报「用了 100 MB」，
meta 会说 140 MB。**三种解法**：① **编译用 box A、运行用 box B**（CMS 的 Batch 题型就是
`Batch.py:238/301`；跨 box 搬产物**可行**，**[实测]** 只要 chown 给目标 box 的 uid）；
② 接受偏差并在题面说明；③ 等 #197。**CMS 没这个问题，因为它的 `cg-mem` 只用来显示，
判超限靠 `--cg-mem` 硬限制——Heurena 若要按内存扣分，必须用 ①。**

**stderr 稳不稳定**：**[源码]** `err()`（`isolate.c:365-380`）把消息前两字符当 status code
再 `fputs(buf, stderr)`，**`--silent` 时不打印**。所以 `OK (0.001 sec real, ...)`
（`isolate.c:129`）和 `Time limit exceeded` **是给人看的，格式没承诺**；机器可读的替代就是
meta 文件。**陷阱**（**[实测]**）：不加 `--silent` 时 isolate 的状态行**和玩家 stderr 混流**
（`PLAYER-STDERR-LINE` 紧接着 `OK (...)`）。Heurena 需要玩家 stderr 做诊断（`stderrTail`），
所以加 `--silent`（**[实测]** stderr 就只剩玩家的输出）或 `--stderr=<box 内文件>`
（**[实测]** 内容干净）。**推荐 `--silent` + 读 meta**，少管一个文件。

**退出码**（**[源码]** `isolate.1.txt:403-406`；**[实测]** 8 种情况全验过）：
**0** = 沙箱正常 + 程序 exit 0（meta 无 status）；**1** = 沙箱正常 + 程序失败
（RE/SG/TO/OOM，meta 有 status）；**2** = **沙箱自身错误**（`status:XX` 或**没有 meta**）。
**`--init` 失败也是 exit 2 且不写 meta**（`meta_open` 在 `--run` 路径上，`isolate.c:1403`）
——**[实测]** 所以「exit 2 + 无 meta」= init 阶段就挂了。**CMS 的三分法可照抄**
（`Sandbox.py:678-702`）：0/1 → 看 meta；2 → 沙箱错；**其它值直接抛异常**。

---

## 四、编译阶段

**`--dir` 的最小集合**：**[实测]** 最小可用就是

```bash
isolate --box-id=$B --cg -E PATH=/usr/bin:/bin \
  --processes=4 --cg-mem=2097152 --time=60 --wall-time=120 \
  --run -- /usr/bin/g++ -O2 -std=c++17 -o prog main.cpp
```

**不需要额外挂 `/etc`**（显式 `--dir=/etc=` 删掉后依然成功）、不需要 `HOME`/`TMPDIR`、
`/tmp` 默认有且可写、`--dir=box=./box:rw` 也是多余的（默认就是它）。
**唯一必需的是 `/usr`。所以「spike 里 `-E PATH` 就够了吗」——是，而且连 `--dir` 都不用加。**

**`--processes` 给多少**：**[实测]** 二分：`=1` → `cannot execute 'cc1plus': vfork: Resource
temporarily unavailable`；`=2` → `collect2: fatal error: vfork: ...`；**`=3` → OK**；
`=4/8/16/128` 都 OK。**g++ 最少要 3 个**（driver + cc1plus + 链接期一个），给 32/64 安全，
CMS 给 1000（防 fork 炸弹的上限）。**它是 `RLIMIT_NPROC`、per-uid**（`isolate.c:811-812`），
一个 box 一个 uid 所以等价 per-box；**[实测]** 相邻两 box 各 `--processes=4` 都只能 fork 3 个、
互不影响。**别用 `--as-uid` 让多 box 共享 uid，否则会互相干扰。**

**`--cg-mem` 给多少**：**[实测]** 空 main.cpp `-O2` = **40 MB**；800 行模板密集源码 `-O2` =
**140 MB**。CMS 给 512 MiB（`conf.py:99`）。**建议 1–2 GB**：够大模板展开，也能快速失败。

**`--fsize`**：**编译阶段不要用**——**[实测]** `--fsize=16`（16 KB）下 g++ 居然也成功产出
15 KB 二进制（限制的是**单个文件**，中间产物都小于 16 KB），这是运气；编译期给 64 MB 或干脆不给。
**运行期有效但别当判据**：**[实测]** `--fsize=1024` 时 Python 写 5 MB 报
`OSError: [Errno 27] File too large`、文件停在 1 MiB，**但程序捕获异常后正常 exit 0**。
**所以它只能当资源保护，不能当「防止写大文件」的判据。** CMS 用 1 GiB（`conf.py:94`）；
我们运行期给 16–64 MB。**编译超时**用两次独立的 `--run`、各带各的 `--time`，没技巧；
`--extra-time` 我们不需要（**[实测]** `--time=0.5 --extra-time=2` 会跑到 2.09 s 才杀，
`isolate.c:583` 的判定是 `ms > timeout && ms > extra_timeout`，**`--extra-time` 更大时会放宽限制**）。

### 4.6 编译失败 vs 运行失败（核心问题）

**isolate 分不出来。** **[实测]**：

```
编译失败 (g++ 语法错):   exit=1  meta: exitcode:1 status:RE message:Exited with error status 1
运行失败 (程序 return 7): exit=1  meta: exitcode:7 status:RE message:Exited with error status 7
```

**字段结构完全一样**，只有 `exitcode` 的值不同，而 g++ 的 1 和「选手故意 exit 1」无法区分。
**没有任何字段能救。**

**CMS 怎么做的——在架构上分开**（`steps/compilation.py` vs `steps/evaluation.py`）：编译那次 `--run` 的结果**就是编译结果**（`compilation.py:118-155`：`EXIT_OK`→成功、`NONZERO_RETURN`→"Compilation failed"、`TIMEOUT`→"Compilation timed out"、`MEM_LIMIT`→"memory limit exceeded"、`SIGNAL`→"killed with signal"），写进 `job.compilation_success` 后 **job 结束**；运行是**另一个 job**（`TwoSteps.py:191` compile、`:226-227` evaluate，**不同的 Sandbox 对象**）。`Batch.py`：`:238` 编译 → digest 存进 `job.executables` → `:301` 评测时取回。

**我们的两条路**（judge 必须居中转发，所以编译和运行必然在同一个 sandbox 进程里）：

**方案 A（推荐）：编译一次 `--run` → 检查产物 → 运行一次 `--run`。**

```python
meta = run_isolate(box, compile_cmd, time=60, processes=64, cg_mem=2<<20, dirs="box:rw")
if meta.status == "XX":   → 平台错误（不是选手的错）
if meta.status == "TO":   → 编译超时 → 判负/违规
if meta.status == "SG":   → 编译器被杀 → 平台问题（或模板炸弹）
if meta.exitcode != 0:    → 编译失败 → 判负/违规
if not (box_dir / "prog").exists():   # ★ exitcode==0 也要验证产物 → 编译失败
meta2 = run_isolate(box, ["./prog"], time=limit, processes=1, cg_mem=mem, dirs="ro")
```

**正确性来自「我们控制了编译和运行是两次不同的 `--run`」**，不是来自某个字段。

**方案 B（我们的现状）：塞进一个进程、用退出码传信号。** 现在的 `runner.py`（`languages.py:68-82`）编译失败 `sys.exit(2)`、成功 `os.execv` 运行。**在 isolate 下依然正确，但**编译器和选手共享同一套 `--processes/--cg-mem/--time`，且编译失败的 stderr 要靠 runner 转存（isolate 的 stderr 混流）。

**建议方案 A**：① 两阶段资源限制可完全不同（spike 已验证的核心能力）；② 产物留在 box 里、运行期只读挂载，选手改不了；③ **检查产物存在性比解析 runner 的 exit 2 更可靠**
（不依赖我们自己的脚本）；④ 编译错误和运行错误在 UI 上能分开。
**代价**：同 box 时 `cg-mem` 累积（§三）——**要么换 box 跑运行，要么接受内存统计偏大。**

---

## 五、已知的坑

**影响我们的 issue**（#195/#186/#158/#159 已修且**[实测]**确认，列出来是为了说明「为什么必须 ≥ 2.6/2.7」）：

| # | 标题 | 状态 | 影响 |
|---|---|---|---|
| **197** | track memory use for each `--run` | **OPEN** | **命中**：`cg-mem` 累积（§三） |
| **201** | Early `SIGINT` not always handled | **OPEN** | 早到的 SIGINT 可能变成 `status:XX`（"Proxy failed before it passed box_pid"）。**取消评测时要容忍 XX** |
| 199 | bind-mount non-directories | OPEN | 只能挂目录；我们不需要（文件写进 box） |
| 195 / 158 | 内存限制 / CPU 时间跨 run 残留 | 已修(2.7) | `memory.max` 每次重写（`cg.c:302-310`）、`cg_time_offset`（`cg.c:320-323`）；**[实测]** 都确认 |
| 186 / 159 | cleanup 在残缺沙箱上失败 / 沙箱数量上限 | 已修 | **[实测]** 从不存在的 box cleanup → exit 0；上限现为 65536 |
| 183 | meta files in working directory | 行为如此 | **[实测]** `--meta=rel.meta` 相对**调用者 cwd**，不是 box。**用绝对路径** |

**[实测]** #201 没复现（5 次不同延迟的 SIGINT 都干净地写成 `status:SG exitsig:2 killed:1`），
**但仍按「XX 可重试」处理**——反正 XX 本来该重试。

**setuid 与安全**：**[源码]** `/usr/bin/isolate` 是 `4754 root:isolate`
（`debian/isolate.postinst:24-25` 用 `dpkg-statoverride` 设的），**只有 root 和 `isolate`
组成员能执行**——**[实测]** 服务账号不加该组直接 `Permission denied`，加了正常。
**这是部署清单里必须有的一步。** **[源码]** `NEWS:38-49`：**2.5 修了 5 个漏洞**
（meta 写入时 GID 没降权、`maybe` 规则的目录存在性 oracle 等），2.6 修了 `/dev/shm`
跨沙箱共享——**版本必须 ≥ 2.6**，我们用 2.7 是对的。**[实测]**
`isolate-check-environment` 本机：swap 开（CAUTION）、ASLR/THP/core 管道（FAIL）——
**只影响可复现性，不影响安全**；要严格计时就按 `isolate.1.txt:439-473` 关掉。

**WSL2 与 cgroup v2**：**[实测]** 本机（Ubuntu 24.04.5 / 6.18.33.2-microsoft-standard-WSL2）
cgroup v2 完整、`isolate.service` active、**没发现 WSL 特有的失败**。**但 WSL 会自己重启**
——调研中途遇到一次：`/tmp` 全清、所有 box 的锁文件消失。**生产别跑在 WSL 里**；若要跑，
把「`/run/isolate/locks` 全空但 `/var/lib/isolate` 全是残留」纳入启动检查。
**[源码]** `isolate.1.txt:485-495` 明确不推荐容器（cgroup 委派问题），WSL 不是容器
但同属共享内核场景——**能跑，但官方不支持**。
**[源码]** 这一版 isolate **只支持 cgroup v2**（v1 已移除，`isolate.1.txt:415-420`），
需要 `isolate.service`（`Delegate=true`）、`cg_root = auto:/run/isolate/cgroup`
（由 `isolate-cg-keeper` 写）、**内核 5.19+**（`memory.peak`）；**swap 必须单独限**
（`cg.c:305-311` 写 `?memory.swap.max=0`，`?` = 文件不存在就跳过）。
**[实测]** `memory.max` 行为（#195 修复后）：给了 `--cg-mem` → 写具体值 + swap=0；
**不给** → 写 `max`，swap 也是 `max`。**所以「不给 `--cg-mem`」= 完全不限内存**
（不是「用默认值」），一个 200 MB 的分配正常完成。

---

## 六、性能数字

全部 **[实测]**，WSL2 / 18 核 / 原生盘（不是 `/mnt/d` 9p），`--cg` 模式。

| 操作 | 耗时 |
|---|---|
| `--init` + `--cleanup` 一对 | **1.75 ms** |
| `--run /bin/true`（box 预建） | **3.13 ms** |
| `--run` + `--meta` | **3.30 ms**（写 meta ≈ +0.17 ms） |
| `--run` + 只读 box / `--run` + `--mem` / `--run` 不用 `--cg` | **3.28 / 2.89 / 3.40 ms** |
| `--init`+`--run`+`--cleanup` 全流程 | **4.88 ms** |
| `--run` + Python 启动 | **15.23 ms**（解释器本身 ≈12 ms） |

**spike 的 2.4 ms 和这里的 3.13 ms** 差异在测量方式（spike 用 `perf_counter` 包 `Popen`；
这里用 shell 循环 + `date`，多 fork/exec 两个进程）。**真实值 2.5–3.5 ms。**
**预建 vs 现建**：3.13 vs 4.88 ms，**差 1.75 ms** 正好是 init+cleanup，**复用 10 次就摊平**；
**但复用会让 `cg-mem` 累积——按内存计分就必须现建。**

**并发**：都跑 `sleep 0.05` 时，1 / 18 / 100 个并发 box 的墙钟是 **56.19 / 56.94 / 56.6 ms**
——**1 → 100 几乎不变**。**[实测]** 100 个不同 box 一波 `/bin/true`：**56.6 ms 总计**，
即 **每 box 边际 0.57 ms**（比单个 3.13 ms 低，并行摊薄）。**box 创建不是瓶颈。**

**交互延迟（Heurena 的核心指标）**：**[实测]** 两个 box、judge 居中转发、**225 轮**
（一局 gomoku）：`total 22.7 ms  p50 81.2 us  p95 187.6 us  max 262.2 us`
——**每轮 0.1 ms 量级，225 轮总共 23 ms**。对照 10 秒 CPU 的局，**交互开销占 0.2%**。
**[实测]** 200 轮 A→B→A echo：**0.099 ms/轮**，形状一致。

**文件 I/O**：写 64 MiB 进 box **120.77 ms**；`--cleanup` 空 box / 64 MiB / 256 MiB =
**1.54 / 6.87 / 18.97 ms**。**写 64 MiB 那 120 ms** 若每局都复制一遍 model.bin 就是每局的
固定成本，**优化：每局一样就用硬链接复用**（`--dir` 不支持单文件，见 issue #199）。
**[实测]** 沙箱内读 64 MiB **不占 `cg-mem`**（只 6.4 MB），512/128/64 MB 限额下都能读完。

---

## 七、还没查清的

| 项 | 状态 |
|---|---|
| `/mnt/d`（9p）上 isolate 的性能 | **未测**。全在原生盘。`回归报告.md` 说 unisolate 在 9p 上慢 4 倍，isolate 可能同样 |
| `RLIMIT_NPROC` 与系统级 `nproc`（`limits.conf`）的叠加 | 未测 |
| PAM/systemd 对「不在 `/etc/passwd` 的 box uid」的影响 | 未测，理论无影响 |
| 用 `memory.peak` 前后做差近似单次 run 内存 | 可行但未实现（#197 的做法） |
| 1000+ 并发 box 的开销 | 未测。100 个已验证可行 |
| #201（早到 SIGINT → XX）的复现条件 | **未复现**（5 次不同延迟都正常） |
| Python 多进程玩家 | **[实测]** `--processes=1` 下 `os.fork` 直接 `[Errno 11]`；多进程玩家必须给 `--processes=N` |

---

## 附：环境与方法

WSL2 Ubuntu 24.04.5，内核 6.18.33.2-microsoft-standard-WSL2，18 核。`isolate` 2.7
（apt，`-rwsr-xr-- root:isolate`），`/etc/subuid` 有 `isolate:100000:65536`，cgroup v2，
`isolate.service` active，`/etc/isolate` 用默认配置。测试脚本在 `/root/iso-tests/`；
box id 用 100–429 段，跑完都 cleanup 了。**没动生产库、没动生产服务、没改 isolate 配置。**
调研中途 WSL 自己重启过一次（约 17:47），`/tmp` 被清空、下载的源码和脚本全丢
——**这本身是一条教训**（§五）。