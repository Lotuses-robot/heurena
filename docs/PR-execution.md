# PR · 执行层：isolate 评测驱动

> 分支 `refactor/isolate-eval`，基线 `master`（`4035728`）。
> 配套 PR 在 `Heurena` 仓库同名分支（27 个 commit）。
> **未合并，未 push。**
>
> 最后更新：2026-11-25 深夜。

---

## 一、这个 PR 做了什么

**把 `unisolate`（7066 行手搓隔离）换成 IOI isolate（setuid C 程序），
`heurena-sandbox` 从「自己实现沙箱」退化成「管 box + 转发 RPC」的薄驱动。**

**7 个 commit，74 个文件，+4730 / −13634 —— 净减 8904 行。**

---

## 二、逐 commit

| hash | 内容 |
|---|---|
| `b75db62` | **isolate 适配层**：`isolate_runner`、`boxpool`、`facts`、语言表 |
| `cc5bb29` | `validate.py` 消费契约 §1.1，逐字段 |
| `63e2a4e` | `spawn` 改成「编译 → reset → 运行」；judge 也进 box；`CompileFailed` |
| `5fc3efe` | **驱动不再需要 root**，不再自己建 cgroup |
| `f6b3939` | 删 `watchdog.py` / `judge_process.py`，加真对局验收工具 |
| `6d23b4b` | **删 `unisolate/`**，旧工具标 RETIRED（不静默失败） |
| `2c0bbdf` | **`kill()` 先发 SIGTERM**——否则每一局的用量都是 0（验收 B1） |

---

## 三、五个实测发现（都是这一轮踩出来的）

1. **isolate 直接 `execve`，不查 `PATH`。** 所有命令必须绝对路径。
   之前调研用绝对路径，所以没暴露。
2. **`killpg(wrapper)` 会把驱动自己杀掉。** wrapper 必须 `start_new_session`。
   第一次跑 e2e 时整个测试进程无声消失。
3. **产物属主是 box uid，驱动 chmod 它是 EPERM。** g++ 本来就给执行位。
4. **judge `sys.exit(0)` 后解释器还在 teardown。** 这时发信号会把干净的
   exit 0 改写成 killed。
5. **`_serve` 的循环顺序。** 先看「judge 还在吗」会把「已 finish 后优雅退出」
   判成 `judge_crashed`。必须先读 socket。

---

## 四、`kill()` 的修复（`2c0bbdf`）——最值得单独说的一个

**验收查出的 B1，症状是静默的数据错误。**

judge 在分出胜负后对两个玩家调 `kill()`。旧实现直接 SIGKILL wrapper，
isolate 来不及走自己的退出路径，**meta 文件没写**，于是 `from_meta({})` 报
`internal_error`、`cpuMs=0.0`、`memPeakKb=0`。

这些数字经过 `handle.wait()` → `outcome.players` → Server → 对局页，
**玩家看到的是假的**。判负结果一直是对的，所以没人发现——
**这是最坏的一类 bug：静默、且只错在用户会看的地方**。

**修法**：SIGTERM 优先。isolate 的 SIGTERM handler 会 kill 子进程树、
chown box、写 meta，然后 exit。等 2 秒（`_KILL_GRACE_S`），超时才 SIGKILL。

**顺带补了一处测试盲区**：`tests/fixtures/judge.py` 之前根本不填
`outcome.players`，和真 judge 不同形，这也是单测抓不到这条的原因。

**验证方式**：临时把 SIGTERM 改回 SIGKILL，新测试报

```
AssertionError: 0.0 not greater than 0.0 : a: a game was played but the CPU
time is zero -- the meta file was never written (status='internal_error')
```

——与验收报告描述的数字逐字一致。**这条测试确实抓得住这个 bug。**

---

## 五、三个设计不变量

契约 §四要求：

1. `compile_in_box` 失败时，`ev_dir` 里**没有产物**
2. `reset_box` 之后，`ev_dir` 里的文件**一个不少**
3. `run_in_box` 返回的 `Popen` 一旦 `wait()` 返回，`meta_path` **已经写完**

外加一条契约原来没写的（`b75db62` 补进契约）：**每个阶段都先 `--init`**。
`--run` 要求 box 已经 init 过，而「谁负责第一次 init」原来是空的。
代价是每阶段多 0.85 ms，换来调用方永远不用想这件事。

---

## 六、测试

```
Ran 193 tests in 17.3s    OK
```

基线 149，新增 44。其中 14 个端到端用例跑真 isolate、真 judge、真 box。

```bash
MSYS_NO_PATHCONV=1 wsl -d Ubuntu-24.04 --user root -- bash -c \
  'cd /mnt/d/Fatalis/Projects/heurena-execution && \
   python3 -m unittest discover -s heurena-sandbox/tests -t heurena-sandbox/tests'
```

**真对局证据**（`sudo -u heurena python3 tools/play_one_game.py`，生产身份不是 root）：

```
move 1: a plays 1,1     move 6: b plays 2,3
move 2: b plays 2,1     move 7: a plays 1,4
move 3: a plays 1,2     move 8: b plays 2,4
move 4: b plays 2,2     move 9: a plays 1,5
move 5: a plays 1,3
result: a_win / five_in_a_row / moves: 9
facts a: status ok, cpuMs 10, memPeakKb 10560
facts b: status ok, cpuMs 10, memPeakKb 10544
OK  the game played out, the facts came back, nothing leaked
```

C++ 路径也通（`memPeakKb: 1448` 证明 `max-rss` 没把编译阶段的 `cg-mem` 算进去）。
10 局并发全成功，`pool.in_use()==0`。

---

## 七、已知未做

| # | 项 | 原因 |
|---|---|---|
| 1 | **`attack_suite.py`（19 个攻击用例）没移植** | harness 写的是 unisolate 的 API。用例本身仍然对，但迁移只做到 1.1–1.9。标了 RETIRED，跑起来立刻 exit 2 并说明原因，不是静默 `ImportError` |
| 2 | **`limit_probe.py` 同上** | 同上 |
| 3 | **`tests/e2e/run_e2e.py` 标了 RETIRED** | 走老载荷。新载荷的真题包 e2e 在 `tests/test_e2e.py`、`tools/play_one_game.py`，以及验收队新增的 6 个脚本 |
| 4 | `README.md` / `CLAUDE.md` / `docs/` 只改了事实错误 | 整体重写不在本任务范围，仍有大量描述 unisolate 架构的段落 |

**第 1、2 条是最值得补的**——19 个攻击用例是安全回归，现在没人跑。

---

## 八、部署注意

1. **服务账号必须在 `isolate` 组里。** 本机已经配好
   （`isolate:x:108:heurena,...`），换机器要检查——`/usr/bin/isolate` 是
   `4754 root:isolate`，不加组直接 `Permission denied`。
2. **驱动不再需要 root**，但**生产的 systemd 单元还没改**（`User=` 为空，
   所以现在是 root）。这是本次上线要做的事，不是代码问题。
3. **`--cg-mem` 单位是 KB**，不是 MB。
4. **isolate ≥ 2.6**（2.5 修了 5 个漏洞，2.6 修了 `/dev/shm` 跨沙箱共享）。
   本机 2.7。
5. **isolate 需要 cgroup v2 + 内核 5.19+**（`memory.peak`）。本机满足。