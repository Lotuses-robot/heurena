# PR · 执行层：isolate 评测驱动

> 分支 `refactor/isolate-eval`，基线 `master`（`4035728`）。
> 配套 PR 在 `Heurena` 仓库同名分支。
> **未合并，未 push。**

---

## 一、这个 PR 做了什么

**把 `unisolate`（7066 行手搓隔离）换成 IOI isolate（setuid C 程序），
`heurena-sandbox` 从「自己实现沙箱」退化成「管 box + 转发 RPC」的薄驱动。**

**74 个文件，+4625 / −13635 —— 净减 9010 行。**

---

## 二、逐 commit

| hash | 内容 |
|---|---|
| `b75db62` | `isolate_runner.py`、`boxpool.py`、`facts.py`、语言表 |
| `cc5bb29` | `validate.py` 消费契约 §1.1，逐字段 |
| `63e2a4e` | `spawn` 改成「编译 → reset → 运行」；judge 也进 box；`CompileFailed` |
| `5fc3efe` | 驱动不再需要 root，不再自己建 cgroup |
| `f6b3939` | 删 `watchdog.py` / `judge_process.py`，加真对局验收工具 |
| `6d23b4b` | **删 `unisolate/`**，旧工具标 RETIRED |

---

## 三、五条实测发现（都是这一轮踩出来的）

1. **isolate 直接 `execve`，不查 `PATH`。** 所有命令必须绝对路径。
   之前调研用绝对路径，所以没暴露。
2. **`killpg(wrapper)` 会把驱动自己杀掉。** wrapper 必须 `start_new_session`。
   第一次跑 e2e 时整个测试进程无声消失。
3. **产物属主是 box uid，驱动 chmod 它是 EPERM。** g++ 本来就给执行位，chmod 删掉。
4. **judge `sys.exit(0)` 后解释器还在 teardown。** 这时发信号会把干净的
   exit 0 改写成 killed。
5. **`_serve` 的循环顺序。** 先看「judge 还在吗」会把「已 finish 后优雅退出」
   判成 `judge_crashed`。必须先读 socket。

---

## 四、三个设计不变量

契约 §四要求队 C 保证：

1. `compile_in_box` 失败时，`ev_dir` 里**没有产物**
2. `reset_box` 之后，`ev_dir` 里的文件**一个不少**
3. `run_in_box` 返回的 `Popen` 一旦 `wait()` 返回，`meta_path` **已经写完**

外加一条契约原来没写的（`b75db62` 补进契约）：**每个阶段都先 `--init`**。
`--run` 要求 box 已经 init 过，而「谁负责第一次 init」原来是空的。
代价是每阶段多 0.85 ms，换来调用方永远不用想这件事。

---

## 五、测试

```
Ran 192 tests in 17.6s
OK
```

命令：
```bash
MSYS_NO_PATHCONV=1 wsl -d Ubuntu-24.04 --user root -- bash -c \
  'cd /mnt/d/Fatalis/Projects/heurena-execution && \
   python3 -m unittest discover -s heurena-sandbox/tests -t heurena-sandbox/tests'
```

基线 149，新增 43。其中 14 个端到端用例跑真 isolate、真 judge、真 box。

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

## 六、已知未做

| # | 项 | 原因 |
|---|---|---|
| 1 | **`attack_suite.py`（19 个攻击用例）没移植** | harness 写的是 unisolate 的 API。用例本身仍然对，但迁移只做到 1.1–1.9。标了 RETIRED，跑起来立刻 exit 2 并说明原因，不是静默 ImportError |
| 2 | **`limit_probe.py` 同上** | 同上 |
| 3 | **`tests/e2e/run_e2e.py` 标了 RETIRED** | 走老载荷。新载荷的真题包 e2e 在 `tests/test_e2e.py` 和 `tools/play_one_game.py` |
| 4 | `README.md` / `CLAUDE.md` / `docs/` 只改了事实错误 | 整体重写不在本任务范围，仍有大量描述 unisolate 架构的段落 |

**第 1、2 条是最值得补的**——19 个攻击用例是安全回归，现在没人跑。

---

## 七、部署注意

1. **服务账号必须在 `isolate` 组里。** 本机已经加好（`isolate:x:108:heurena,...`），
   换机器要检查——`/usr/bin/isolate` 是 `4754 root:isolate`，不加组直接
   `Permission denied`。
2. **驱动不再需要 root。** 这是净收益：攻击面只剩 isolate 那一个 setuid 二进制。
3. **`--cg-mem` 单位是 KB**，不是 MB。
4. **isolate ≥ 2.6**（2.5 修了 5 个漏洞，2.6 修了 `/dev/shm` 跨沙箱共享）。本机 2.7。