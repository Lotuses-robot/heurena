# 验收报告：isolate 迁移（队 E）

> 2026-11-25。**只读验收。** 没有改 `server/src/`、`server/problems/`、执行层源码。
>
> 结论先说：**14 行基线 verdict 复现 12 行**，2 行是真回归（`player-crashes`，
> 两个题包各一条，同一根因）。另外查出 **1 个更严重的诊断数据回归** 和
> **2 个 Server 部署缺口**。其余验收点全部通过。

---

## 零、怎么跑

所有验收脚本是新增文件，在
`heurena-execution/heurena-sandbox/tests/e2e/`：

| 文件 | 做什么 |
|---|---|
| `acceptance_isolate.py` | 14 行基线 verdict 逐行对拍；跑**真 sandbox 进程**（`python -m heurena_sandbox`），因此 outage 场景真的经过轮询退避 |
| `acceptance_extras.py` | 五种失败 kind、numpy、并发 8 局 |
| `acceptance_model.py` | 64 MiB `model.bin` 走完整 HTTP → 数据库 → `/work` → 沙箱 |
| `inspect_scenario.py` | 某一场景的完整 outcome（诊断回归时用） |
| `diagnose_facts.py` | 正常对局结束时玩家 facts 的实际值 |
| `observe_concurrency.sh` | 跑的时候采样 box 目录 / cgroup / 进程数峰值 |

统一跑法（WSL，生产身份 `heurena`，不是 root）：

```bash
sudo -u heurena env PYTHONPATH=<exec>/heurena-sandbox/src \
  python3 tests/e2e/acceptance_isolate.py \
    --pack-root /opt/e-verify/heurena/server/problems \
    --scratch-root /tmp/heurena-acc
```

> **仓库在 `/mnt/d`（9p）上。** 我把两份仓库复制到 `/opt/e-verify/`
> （原生盘）跑的，`--pack-root` 指向副本。题包内容与仓库一致
> （`cp -a server/problems/.`），没有任何修改。

---

## 一、14 行 verdict 逐行对照（**最硬的一条**）

判据：`docs/01-沙箱与执行层/基线-对拍verdict.md`。种子 `e2e-seed`（基线用的同一个，
`random.Random(seed).random() < 0.5` → **a 执黑**，与基线一致）。

### gomoku（7 行）

| # | 场景 | 基线 verdict | 实际 verdict | 耗时（基线） | 判定 |
|---|---|---|---|---|---|
| 1 | recovers-from-outage | `a_win / five_in_a_row` | `a_win / five_in_a_row` | 19.2s（19.2s） | **PASS** |
| 2 | diagonal-vs-empty | `a_win / five_in_a_row` | `a_win / five_in_a_row` | 0.2s（0.2s） | **PASS** |
| 3 | foul-forbidden | `b_win / foul:forbidden` | `b_win / foul:forbidden` | 0.2s（0.1s） | **PASS** |
| 4 | garbage-protocol | `a_violation / protocol:unreadable` | `a_violation / protocol:unreadable` | 0.1s（0.1s） | **PASS** |
| 5 | illegal-move | `b_win / illegal_move` | `b_win / illegal_move` | 0.2s（0.2s） | **PASS** |
| 6 | player-crashes | `a_violation / unresponsive` | **`a_violation / crashed`** | 0.1s（0.2s） | **REGRESSION** |
| 7 | player-burns-cpu | `a_violation / limit:cpu` | `a_violation / limit:cpu` | 10.2s（10.1s） | **PASS** |

### gomoku-reverse（7 行）

| # | 场景 | 基线 verdict | 实际 verdict | 耗时（基线） | 判定 |
|---|---|---|---|---|---|
| 8 | recovers-from-outage | `b_win / reversed:five` | `b_win / reversed:five` | 19.2s（19.2s） | **PASS** |
| 9 | diagonal-vs-empty | `b_win / reversed:five` | `b_win / reversed:five` | 0.2s（0.1s） | **PASS** |
| 10 | foul-forbidden | `a_win / illegal_move` | `a_win / illegal_move` | 0.1s（0.2s） | **PASS** |
| 11 | garbage-protocol | `a_violation / protocol:unreadable` | `a_violation / protocol:unreadable` | 0.1s（0.1s） | **PASS** |
| 12 | illegal-move | `b_win / illegal_move` | `b_win / illegal_move` | 0.2s（0.2s） | **PASS** |
| 13 | player-crashes | `a_violation / unresponsive` | **`a_violation / crashed`** | 0.1s（0.2s） | **REGRESSION** |
| 14 | player-burns-cpu | `a_violation / limit:cpu` | `a_violation / limit:cpu` | 5.3s（5.1s） | **PASS** |

**12/14 逐字一致。** 两条 REGRESSION 是同一根因（见 §五 B1）。

### 基线 §三 的五条附加判据

| # | 判据 | 结果 |
|---|---|---|
| 1 | gomoku 7 行逐字一致 | 6/7（`player-crashes` 例外） |
| 2 | reverse 7 行逐字一致 | 6/7（同上） |
| 3 | `recovers-from-outage` 仍 ~19 s | **19.18 / 19.15 s** ✅（并有 3 次 503 退避） |
| 4 | `player-burns-cpu` 仍是 `limit:cpu`，两包比例 ~2:1 | 10.21s : 5.28s = **1.93:1**（基线 10.1:5.1 = 1.98:1）✅ |
| 5 | 跑完 `/var/lib/isolate` 与 cgroup 全空 | ✅ 见 §四 |

> **耗时对比的公平性。** 基线 19.2 s 含 8 s 停服 + 4 s 的 `serve_after` 闸门；
> 我第一次跑只有 8 s 停服、没有闸门，得到 15.1 s——**那是我的测试少了一个变量，
> 不是迁移快**。补上闸门后逐秒重合（19.18 vs 19.2）。这条记在这里，因为它说明
> 「差不多快」不能当证据。

---

## 二、五种失败 kind 的实际输出

判据：`kind` 是平台记录的那一个，不是「有响应」。

| kind | 用例 | 期望 | 实际 | 耗时 |
|---|---|---|---|---|
| 编译失败 | cpp 语法错 | `a_violation / compile_failed` | `a_violation / compile_failed` | 0.15s |
| 运行崩溃 | 玩家 import 期抛异常 | `a_violation / crashed` | `a_violation / crashed` | 0.10s |
| 超时 | 玩家读完开局后 `sleep(600)` | `a_violation / limit:wall` | `a_violation / limit:wall` | 4.22s |
| OOM | 玩家循环 `bytearray(16 MiB)` | `a_violation / limit:memory` | `a_violation / limit:memory` | 0.15s |
| 违规 | 玩家打印协议外的一行 | `a_violation / protocol:unreadable` | `a_violation / protocol:unreadable` | 0.10s |

五种全部对上。命令：

```bash
sudo -u heurena env PYTHONPATH=<exec>/heurena-sandbox/src \
  python3 tests/e2e/acceptance_extras.py --skip-concurrent
```

> **超时用例的一个坑**（我自己踩的）：`cpuMs` 不能大于 `wallMs`——`validate`
> 会拒掉。第一版写 `cpuMs=5000, wallMs=4000`，得到
> `dispatch rejected: limits.cpuMs (5000) is greater than limits.wallMs (4000)`。
> 这是驱动**正确**的行为。改成 `cpuMs=3500, wallMs=4000` 后墙钟先响。

---

## 三、numpy 能 import

判据：`docs/01-沙箱与执行层/最终架构-isolate.md` §6.2（强制 `OPENBLAS_NUM_THREADS=1`）。

玩家进程（真沙箱、`procLimit: 8`、`playerMemMb: 512`）自报：

```
NUMPY-REPORT version=2.5.5 threads_env=1 matmul_sum=352321536.000000000
```

- numpy 版本 2.5.5，和题面（`statement.md:68`）写的一致
- `OPENBLAS_NUM_THREADS=1` 确实传进了玩家进程
- 256×256 `full(3.0) @ full(7.0)` 求和 = `352321536.0`（= 256×256×3×7×256，可验算）
- 报告走的是玩家的 stderr → 驱动 ring buffer → judge 的 `players.a.stderrTail`，
  也就是**产品链路本身**，不是旁边另起一个 subprocess

---

## 四、泄漏检查（跑前 vs 跑后）

采样对象：`/var/lib/isolate` 的 1000–1099 号段、`isolate.slice` 下的 box cgroup、
uid 落在 subuid 段（100000–165535）或名为 `isolate` 的进程。

| 时点 | box 目录 1000–1099 | box cgroup | 1000xx 进程 | 评测目录 |
|---|---|---|---|---|
| 跑前 | （无） | （无） | （无） | — |
| 跑后 | （无） | （无） | （无） | （无） |

```
leak check, before:
  boxes 1000-1099  (none)
  cgroups          ['isolate.service', 'isolate.service/daemon']
  processes        (none)
...
leak check, after:
  boxes 1000-1099  (none)
  cgroups          ['isolate.service', 'isolate.service/daemon']
  processes        (none)
  evaluation tree  (gone)
box pool still in use: 0
```

`isolate.service` 和 `daemon` 是 isolate 自己的常驻结构，不是泄漏。
另外 `/usr/sbin/isolate-cg-keeper` 是 isolate 的守护进程，也不是泄漏。

**注**：`player-crashes` 与 `out-of-memory` 两个用例专门制造了非正常退出，
两者跑完都没有残留。这条比「正常对局不泄漏」更难，值得单独说。

---

## 五、并发 8 局

- 8 局同时放出，**8/8 完成**，verdict 全部正确（`b_win / foul:forbidden`）
- 总耗时 2.26 s（每局玩家先等 2 s 再落子，所以这 2.26 s 意味着它们确实重叠）
- 采样到的峰值：**24 个 box 目录 + 24 个 box cgroup 同时存在**（8 局 × 3 box）
- 每局用到的 box id 互不相同（日志里 1000–1023 各用一次）
- 跑完池子 `in_use() == 0`

```
peak boxes=2 box-cgroups=2 processes=45
peak boxes=8 box-cgroups=8 processes=59
peak boxes=24 box-cgroups=24 processes=107
max boxes: 24   max box cgroups: 24
```

> **第一版并发测试是假通过。** 我用 `first_empty` vs `first_empty`，一局 40 ms，
> 8 局在 0.3 s 内全部跑完——结果对，但没有重叠。加了「玩家先 sleep 2 s」之后
> 才真的同时存在 24 个 box。**「8 个结果回来了」和「8 个同时在跑」是两件事。**

---

## 六、64 MiB `model.bin` 端到端

真 Server（`python -m heurena_server`，原生盘，uvicorn）+ 真 sandbox 进程 +
真 isolate + 真题包。链路与证据：

```
server http://127.0.0.1:37287  (models dir /srv/heurena/models)

1. upload 64 MiB through multipart
   upload 64.0 MiB in 0.7s; modelHash df361ab2…65f778
2. blob at /srv/heurena/models/df361ab2….bin (67108864 bytes)
3. match started: {"status": "running", "gamesCompleted": 0, "gamesTarget": 10}
4. match finished: True
   10 game(s) recorded
5. verdict a_win; /record carried data keys ['black','board','endReason','foul','moves','timing']
   a: MODEL-REPORT size=67108864 sha256=df361ab2…65f778 cwd=/box
```

逐条对应验收要求：

| 环节 | 证据 |
|---|---|
| HTTP 上传（真 multipart 路由） | `PUT …/mysubmission` 200，0.67 s，`modelBytes: 67108864` |
| Server 落盘（内容寻址） | `<sha256>.bin`，67108864 字节 |
| `/work` 只给路径不给字节 | `players.a.modelRef` 是**同机绝对路径**；`judge.files` 里没有模型 |
| 驱动复制进玩家沙箱 | 身份口径在玩家那边：`cwd=/box` |
| **玩家进程读出全部 64 MiB** | 玩家自报 `size=67108864 sha256=…65f778`，与上传的 digest **逐字一致** |

玩家报告从数据库的 `versus_records.outcome` 直接读出来
（`/record/{id}` 按设计只转发 `outcome.data`，不含 `players`——这是 L57 的正确行为，
不是缺陷）。

> **这个测试花了最久，因为踩了三个坑，都记在这里：**
> 1. `uvicorn --port 0` 日志里写的是「请求的 0」不是「绑定的端口」，我按日志拼 URL，
>    请求打到了上一轮残留的进程上（它答 201 然后 500）。改成先取空闲端口。
> 2. 模型长度算错：`64MiB // 33 * 33 = 67108833`，比 64 MiB 少。改成向上取整再截断。
> 3. **`models_dir` 没有命令行参数**（见 §七 A2），只能读 Server 自己的
>    `Config().models_dir`。

---

## 七、发现的 bug（按严重程度排序）

### B1（严重）正常对局结束时，玩家 facts 全部丢失

> **已修（`2c0bbdf`，执行层）。** 修法与验证见本节末尾。

**现象**：任何一局正常结束的对局（胜负由棋盘决定），双方玩家的
`status / exitCode / cpuMs / memPeakKb` 全是空值或 0：

```
verdict: a_win / five_in_a_row
  a: status='internal_error' exitCode=None cpuMs=0.0 memPeakKb=0
     reason='the run left no meta file; isolate was killed before it could write one'
  b: status='internal_error' exitCode=None cpuMs=0.0 memPeakKb=0
```

对 `foul:forbidden` 结束的对局同样。

**根因**：`player.PlayerRun.kill()` 对 isolate wrapper 发 `SIGKILL`；
isolate 在退出路径里写 `--meta`，被 SIGKILL 就没有机会写。`wait()` 随后
`read_meta` 得到空字典，`facts.from_meta({})` 返回 `internal_error`。

代码注释（`player.py:31-33`）说这是**已知的**权衡——「SIGKILL 到 wrapper 会留下
player 在跑，由 teardown 的 `cleanup_box` 收尾」——但**没算到代价是诊断数据全丢**。

**与旧实现对比（同机实测）**：

```
旧（unisolate）: status='killed' exitCode=None cpuMs=2.13 memPeakKb=1280
新（isolate）  : status='internal_error' cpuMs=0.0 memPeakKb=0
```

**影响**：玩家提交跑完一局后，看到的 CPU / 内存 / 退出码全是假的。
题包把 `players` 放进 outcome 就是为了这个（`judge.py` 的 `_player_facts` 注释）。
**数据在生产里会是错的**，而且不报错。

**复现**：

```bash
sudo -u heurena env PYTHONPATH=<exec>/heurena-sandbox/src \
  python3 tests/e2e/diagnose_facts.py
```

**建议方向**（不改代码，只记录）：`kill()` 先发 `SIGTERM` 让 isolate 走完
meta 写入路径（`judge_box.finish` 已经这么做：SIGTERM 再 SIGKILL），或者
在 `kill()` 里同步等 meta 出现再返回。

---

#### B1 已修（`2c0bbdf`，执行层 `heurena-execution`）

**修法**：`kill()` 改成 SIGTERM 优先，等 2 秒（`_KILL_GRACE_S`），超时才 SIGKILL。
isolate 的 SIGTERM 路径是 kill 子进程树 → chown box → 写 meta → exit
（`调研-isolate最佳实践.md` §二 实测过）。`from_meta` 的 `killed_by_caller`
分支本来就保留 `common` 里的真实用量，所以状态是 `killed`、数字是真的。

**顺带补了一处测试盲区**：`tests/fixtures/judge.py` 之前根本不填
`outcome.players`，和真 judge 不同形，这也是单测抓不到这条的原因。现在它
在 `kill()` 之后调 `_facts()`，和 `problems/gomoku/judge.py` 的做法一致。

**验证**（新增 `test_a_finished_game_reports_real_usage_for_both_players`）：

我临时把 SIGTERM 改回 SIGKILL 跑了一次，测试报

```
AssertionError: 0.0 not greater than 0.0 : a: a game was played but the CPU
time is zero -- the meta file was never written (status='internal_error')
```

——与上面「现象」里的数字逐字一致。**这条测试确实抓得住这个 bug。**
改回来之后 193 单测全绿。

---

### B2（严重，导致 2 行基线 REGRESSION）`player-crashes` 的 reason 从 `unresponsive` 变成 `crashed`

**现象**：两个题包各一行。

```
基线: a_violation / unresponsive
实际: a_violation / crashed
```

**根因**：不是这条路径特有的，而是 B1 的一个分支。`player-crashes` 的玩家
在开局时崩溃，judge 等待读行时发现它死了，随即 `_finish_sides` 先 `kill()` 再
`wait()`。两种实现给 judge 看到的 `status` 不同：

| 实现 | 玩家自己是怎么死的 | judge 拿到的 status | `DEATHS[status]` | 最终 reason |
|---|---|---|---|---|
| 旧（unisolate） | `RuntimeError` → 退出码 1 | **`killed`**（caller kill 赢过自身的退出记录） | 表里没有 → 兜底 | **`unresponsive`** |
| 新（isolate） | 同上 | **`nonzero_exit`** | `"crashed"` | **`crashed`** |

`judge.py` 的 `DEATHS` 表没有 `killed`（注释说「`killed` 表示 judge 结束了它，
不是玩家死了」，是故意的），所以旧路径落在兜底的 `unresponsive`。
新路径给的是 `nonzero_exit`，命中 `crashed`。

> **2026-11-25 更正：这**不是** B1 的分支，两者独立。**
>
> B1 修好之后我重跑了 14 行对拍（`acceptance_isolate.py`，原生盘、生产身份）：
> **仍然是 12/14，`player-crashes` 仍是 `crashed`。** 但玩家 `a` 的 facts 已经
> 是真的了（`cpuMs: 11.0`、`memPeakKb: 10548`），B1 确实修好了。
>
> **这是 `judge.py` 注释里写明的已知竞态**：
>
> > Measured: `kill()` at 0 ms after the child died gives `killed`; at 50 ms
> > it gives `nonzero_exit`. Same submission, different verdict.
>
> 旧路径撞的是 0 ms，新路径撞的是 50 ms。**基线记录的是这个竞态的一侧。**
>
> **更准确的是新行为**：玩家自己 `exit 1` 崩溃，报 `crashed` 比报
> `unresponsive` 对。`unresponsive` 是旧实现的兜底路径，不是设计意图。
>
> **要不要改基线，是用户的决定**（见下文「待定」）。代码不改：这个竞态在
> `judge.py` 里已经文档化，且 verdict 的判负方向完全一致。

**注意**：**这不是我把测试写错了**。我用 baseline worktree（commit `86ea996`）
的旧实现 + `8d20728` 的旧 judge 在**同一台机器上重跑**了这一局：

```
$ sudo python3 tests/e2e/run_e2e.py --pack <legacy-pack> --only player-crashes
  ok    player-crashes  0.2s  a_violation / unresponsive
```

新旧同机对比，确认是行为改变，不是环境差异。

**稳定性**：新路径连跑 8 次，8/8 都是 `crashed`（不是竞态）。

**严重程度判断**：verdict 的**结果**（`a_violation`，a 判负）是对的，
只有 `reason` 这个给人看的词变了。按 `docs/01-沙箱与执行层/基线-对拍verdict.md`「逐字复现」
的判据它是回归；按「判负结果是否仍然正确」它是通过。**两条我都列出来，
由你判断这条要不要接受。**

**复现**：

```bash
sudo -u heurena env PYTHONPATH=<exec>/heurena-sandbox/src \
  python3 tests/e2e/acceptance_isolate.py --only player-crashes
```

---

### A1（中）生产沙箱仍在跑 11:45 的旧版，且以 root 运行

**现象**：`heurena-sandbox.service` 的 `MainPID` 跑的是
`/usr/local/lib/python3.12/dist-packages/heurena_sandbox/`（11:45 安装），
里面**还有 `watchdog.py`、`languages.py`，`__main__` 里有 5 处 `unisolate`**。
systemd 单元**没有 `User=`**，所以以 root 运行。

```
$ stat -c "%y" .../heurena_sandbox/__init__.py
2026-11-25 11:45:00
$ ls .../heurena_sandbox/ | grep -E "unisolate|watchdog|isolate_runner"
languages.py
watchdog.py
```

**影响**：「驱动不需要 root」这条验收点，**在生产上还没成立**。
现在的服务既没有 isolate 驱动，也不是非 root。

**这与 `MEMORY.md` 里的教训是同一类**（「沙箱装完必须重启」）：
`install.sh` 装了新代码，但服务没重启就是旧模块。**部署新驱动之前，
必须 `systemctl restart heurena-sandbox` 并确认 `MainPID` 的 uid。**

**复现**：

```bash
wsl -d Ubuntu-24.04 --user root -- bash -c \
  'systemctl cat heurena-sandbox | grep -c User=; \
   ls /usr/local/lib/python3.12/dist-packages/heurena_sandbox/ | grep -E "watchdog|unisolate"'
```

---

### A2（中）`models_dir` 不可配置，且默认目录普通用户写不进去

> **已修（`dfeeceb`，Server）。** `__main__` 加 `--models-dir`（缺省 None →
> 用 `Config.models_dir`，默认路径只在一个地方定义）；`write_model_file`
> 捕获 `PermissionError`，把两个出路写进错误：chown 目录，或用 `--models-dir`。
> 新增 `tests/test_cli.py` 锁住这个参数。

**现象**：`/work` 的 `modelRef` 指向 `Config().models_dir`，默认
`/srv/heurena/models`。`__main__.py` 构造 `Config(secure_cookies=...)`，
**没有 `--models-dir` 参数，也没有环境变量**。而该目录是 `root:root 755`：

```
$ sudo -u heurena test -w /srv/heurena/models && echo yes || echo no
no
```

**影响**：Server 一旦不以 root 运行（生产现状是用户自己的机器，`heurena-service.sh`
用用户身份起），**每一次带 model.bin 的提交都会 500**：

```
PermissionError: [Errno 13] Permission denied: '/srv/heurena/models/tmp….tmp'
```

这条是我跑 model.bin 验收时撞出来的——第一次尝试以 `heurena` 起 Server，
上传 500；`/root` 起则成功。**部署时要么目录 chown 给服务账号，要么给个
`--models-dir`。** 现在两者都没有。

**复现**：

```bash
# 以写不进 /srv 的用户起 Server，然后带 model 提交：
sudo -u heurena env PYTHONPATH=<server>/src python3 -m heurena_server \
  --db /tmp/x.db --problems-dir <problems> --port 8898
# PUT multipart 带 model → 500，日志里是上面那行 PermissionError
```

---

### A3（低）`--check-pack` 之外，`judge.files` 上限与 `modelRef` 校验只在一侧

抄自契约 §五的验证方式表：`modelRef` 落盘由「队 A 写文件 + B + C 读」三方负责。
实测**端到端是通的**（§六），但**两侧都没有单测覆盖「路径存在但不是文件」
（比如目录）与「文件存在但读不了」**。这不是 bug，是覆盖缺口，记在这里。

---

## 八、没验到的项，和为什么

诚实清单。这些我**没有**验证，不要当成通过。

| 项 | 为什么没验 |
|---|---|
| **生产服务跑新驱动** | 生产装的是旧版（A1）。切到新驱动要 `install.sh` + `systemctl restart`，那是部署动作，不在验收范围，也不该我动 |
| **以非 root 跑生产 sandbox** | 同上。我在验收里**全部**用 `sudo -u heurena` 跑（这是验收点，成立），但**生产单元文件没有 `User=`**，所以生产还不成立 |
| **真 Server + 真 sandbox 的完整 14 局对拍** | 我的 14 行对拍用的是「真 sandbox 进程 + 假 server」，因为要控制 outage/gate 时序。真 Server 那条链路只跑了 model.bin 用例（10 局）+ 687 个 Server 单测。两条链路的接缝由 `tools/check_contract_seam.py` 覆盖（跑过，通过） |
| **`recovers-from-outage` 对真 Server 的 30 s hold** | 我的假 server 用 5 s hold（和基线同），真 Server 是 30 s。**长 hold 下的退避行为没验** |
| **gomoku-reverse 的 64 MiB model.bin** | 只验了 gomoku。reverse 的 `meta.json` 结构相同，但没有实跑 |
| **C / C++ 玩家的 model.bin** | model.bin 是给 Python/numpy 用的；cpp 路径没验 |
| **Z1（玩家文件覆盖题包文件）的攻击验证** | 新载荷结构上已经消掉（玩家代码只有一个入口 `players.<side>.source`，不进 `judge.files`），但我**没有构造攻击载荷去试**。这是「读代码判断」，不是「实测」 |
| **`/var/lib/isolate` 之外的位置**（比如 `/run/isolate`） | 只查了三处：box 目录、box cgroup、1000xx 进程 |
| **压力下的资源泄漏**（连续几百局） | 只跑了 14 + 5 + 8 + 10 局，共 37 局 |
| **judge 自身 OOM 的处理** | `judge_box` 有 `judgeMemMb` 上限，但没构造「judge 吃爆内存」的用例 |

---

## 九、回归测试（确认我没弄坏东西）

| 套件 | 结果 |
|---|---|
| 执行层单测（`heurena-sandbox/tests/`） | **192 passed**，17.4 s |
| Server 单测（`server/tests/`） | **687 passed**，7.4 s |
| 契约接缝（`server/tools/check_contract_seam.py`） | **OK**，`evaluationWallMs = 125000 > 2 × 60000` |

> 契约文档 §1.1 的样例写 `evaluationWallMs: 90000` 配 `wallMs: 60000`，
> **不满足 §1.2 的 `> 2 × wallMs`**。`validate.py:164` 的注释已经指出这点，
> 实测 Server 产出的是 125000，是**规则对、样例错**。建议改文档样例。

---

## 十、一句话总结

迁移本身是**基本成功**的：14 行基线 verdict 12 行逐字复现，五种失败 kind 全对，
64 MiB model.bin 全程走通，泄漏归零，8 局真并发，numpy 可用。

**两个必须处理的问题**：

1. **B1**：正常对局的玩家诊断数据（CPU / 内存 / 退出码）**全丢**，且静默——
   这是产品数据正确性问题，比 verdict 那两行更值得先修。
2. **A1/A2**：生产还在跑旧驱动（root），且 `models_dir` 不可配置、
   普通用户写不进去。**切驱动之前必须先解决这两个，否则一上线就是
   「所有带 model 的提交 500」。**

---

## 十一、修复状态（2026-11-25 收口）

| # | 问题 | 状态 | commit |
|---|---|---|---|
| **B1** | 正常对局的玩家 facts 全丢 | **已修**，有能失败的测试 | `2c0bbdf`（执行层） |
| **B2** | `player-crashes` 的 reason 变了 | **不改代码**，是 `judge.py` 里已文档化的竞态，新行为更准 | — |
| **A2** | `models_dir` 不可配置 | **已修**，加 CLI 参数 + 可读错误 | `dfeeceb`（Server） |
| **A1** | 生产跑旧驱动、以 root | **未做**。这是部署动作，不是代码问题 | — |

### B2 为什么不改代码

`judge.py:415-419` 自己写着：

> Measured: `kill()` at 0 ms after the child died gives `killed`; at 50 ms
> it gives `nonzero_exit`. Same submission, different verdict.

旧路径撞 0 ms，新路径撞 50 ms。**基线记录的是竞态的一侧。**
玩家自己 `exit 1` 崩溃报 `crashed`，比旧实现的兜底 `unresponsive` 更准确，
判负方向也完全一致。

**要改的是基线，不是代码。** 这需要用户拍板：`docs/01-沙箱与执行层/基线-对拍verdict.md`
的那两行要不要更新成 `crashed`。

### A1 是部署清单，不是代码

`heurena-sandbox.service` 没有 `User=`，所以是 root；装的还是 11:45 的代码。
切换时要：

```bash
# 1. 装新执行层
cd <execution> && ./install.sh
# 2. 给服务账号加 isolate 组（本机已有）
groups heurena | grep -q isolate || usermod -aG isolate heurena
# 3. 单元文件加 User= 和 Group=
#    [Service]
#    User=heurena
#    Group=heurena
# 4. 重启，并确认 MainPID 的属主不是 root
systemctl daemon-reload && systemctl restart heurena-sandbox
ps -o user:12,pid,cmd -p $(systemctl show heurena-sandbox -p MainPID --value)
```

**第 4 步不能省。** `MEMORY.md` 里的教训和事故文档都记着同一件事：
`install.sh` 装了但没重启，服务还是旧模块。