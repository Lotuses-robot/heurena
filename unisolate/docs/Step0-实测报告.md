# unisolate — Step 0 实测报告

> 日期：2026-11-16
> 环境：WSL 2.7.14 / Ubuntu 24.04.5 / 内核 6.18.33.2-microsoft-standard-WSL2 / Python 3.12.3 / 18 核
> 目的：回答 `架构设计.md` §八 的八项待测，**据实修正设计**
> 探针：`probe_step0.py` + `shim_probe.py`（一次性代码，不是 unisolate 本身）
> 复现：
> ```bash
> wsl -d Ubuntu-24.04 --user root -- python3 -u /mnt/d/.../unisolate/docs/probe_step0.py
> ```

---

## 摘要

**34 项断言，33 项通过。唯一的 FAIL 是探针在报告它自己放在了 9p 文件系统上。**

| # | 待测 | 结论 |
|---|---|---|
| 1 | 嵌套 cgroup + `subtree_control` | ✅ 可用，但**控制器只能开在祖先上**（见 §1，设计要改） |
| 2 | cgroup 建 / 销耗时 | ✅ 0.02 ms，完全可忽略 |
| 3 | `cgroup.kill` 清 double-fork + setsid 逃逸 | ✅ 清得干净 |
| 4 | shim 端到端（ns / uid / 管道 / cgroup 存活） | ✅ 全部成立 |
| 5 | 启动成本 | ✅ 原生盘 22 ms；⚠️ **在 `/mnt` 上是 90 ms** |
| 6 | CPU 轮询超调 | ✅ 8–13 ms，最坏 12.8% |
| 7 | `cpu.stat` 精度 | ✅ **没有 rstat 滞后**（设计里的假设是错的，见 §7） |
| 8 | 同 uid 互见 | ❌ **`kill(-1)` 能杀掉全场所有 Player**（见 §8） |

**三条要改设计的发现**：控制器不能开在叶子（§1）、CPU 归属而非精度是唯一误差源（§7）、
同 uid 的杀伤面比预想的大得多（§8）。

**§8 之后追加的验证**（uid 池方案落地前）：见 §九。

---

## 一、嵌套 cgroup

```
/sys/fs/cgroup/heurena_probe/          ← 开 +cpu +memory +pids
  └── eval-0/                          ← 开 +cpu +memory +pids
        └── p1/                        ← 叶子，不开任何控制器
            cpu.stat  memory.max  pids.max  cgroup.kill  memory.events   全在 ✅
```

**⚠️ 踩到的规则（第一次跑就是 `EBUSY`）**：

> 一个 cgroup 只要 `cgroup.subtree_control` 非空，就**不能直接放进程**（no-internal-process）。

我最初把控制器开到了叶子 `p1` 上，然后往里写 `cgroup.procs` → `Device or resource busy`。

**对设计的修正**：unisolate 建 cgroup 时，控制器开在**父目录**，叶子留给进程。
这条直接改了 `架构设计.md` §八-1 的验收标准——原来只写「能建嵌套」，现在要写清在哪一层开。

`cgroup.kill` 存在（内核 ≥ 5.14），递归语义可用。

## 二、cgroup 建 / 销耗时

| 指标 | 实测 |
|---|---|
| `mkdir` + `rmdir` 一次 | **avg 0.020 ms，p95 0.038 ms**（20 次） |

比解释器启动（~10 ms）小两个数量级。**每次 spawn 新建 cgroup 完全可接受**，不需要池化。
这条关掉了 `架构设计.md` §七 关于「是否复用」的悬念。

## 三、`cgroup.kill` vs 逃逸进程

构造最坏情况：

```python
打开 cgroup.procs 写自己 → fork() → 父立刻 _exit(0) → 子 setsid() → sleep(60)
```

结果：

| 检查 | 结果 |
|---|---|
| 孙进程仍被 cgroup 追踪 | ✅ `procs=['491']`（父已死，孙还在） |
| `cgroup.kill` 写 1 后 | ✅ cgroup 空、`kill(pid, 0)` 全部 `ESRCH` |

**结论**：`setsid` + 双 fork 逃不出 cgroup。递归杀的前提成立。
这条支撑 S22 第②层（Evaluation 墙钟一次 `cgroup.kill` 清空整棵树）。

## 四、shim 端到端

一个 Player 程序在笼子里自报状态，17 项全部通过：

| 检查 | 实测 |
|---|---|
| uid | `999` ✅ |
| cwd | `/work` ✅ |
| mount / net / ipc namespace | 三个都与父进程不同 ✅ |
| **user namespace** | **与父相同** ✅ —— setuid 是真的降权，不是 user ns 内的假 root |
| `/mnt` `/root` `/home` `/dev/shm` | 全部为空 ✅ |
| `/work` 内容 | `['main.py']` ✅ |
| 代码可写？ | 否（0444）✅ |
| `/work` 可写？ | 是 ✅ |
| `/tmp` 可写但不含宿主粘的 sentinel | 是 / 看不见 ✅ |
| `/root` 可读？ | `PermissionError` ✅ |
| env | 恰好 `PATH LANG HOME TMPDIR` 四项 ✅ |
| `HEURENA_*` | 不存在 ✅ |
| **exec 后 pid 不变** | Player 492 == Popen 492 ✅ |
| **exec 后仍在 cgroup 内** | 运行中读到 `['492']` ✅ |
| AppArmor 拒绝 | 0 条 ✅ |

**`CLONE_NEWIPC` 在 WSL 内核上可用** —— 这一条原来是 Q2 的顾虑，现在确认了。

**整条 shim 跳转墙钟（spawn → Player 第一行输出）：74.5 ms**（其中大头是 9p，见 §5）。

### 测量方法上的一个坑（记下来，避免以后重犯）

第一次查「Player 在不在 cgroup 里」是**进程退出之后**才读 `cgroup.procs`，读到空，误判失败。
cgroup 成员关系只能对**活着的进程**观测。Player 程序里加了 `sleep(3)` 才测到。

## 五、启动成本

| 路径 | 墙钟 | CPU |
|---|---|---|
| `python3 -u -I -c pass`（基线） | 10.8 ms | 10.5 ms |
| `python3 -S -B -c pass`（shim 解释器下限） | 5.7 ms | 5.5 ms |
| shim 跳转，**装在 `/mnt/d` 上** | **89.2 ms** | 27.5 ms |
| shim 跳转，**装在 WSL 原生盘** | **≈ 22 ms** | — |

**⚠️ 9p 是墙钟瓶颈，不是 CPU 瓶颈。**

- `/mnt/d` 是 Windows 盘，走 9p 协议。每次 spawn 都要把 shim 的源码从 9p 读一遍
- 原生盘 22 ms vs `/mnt` 90 ms —— **差 4 倍**
- 探针自己就躺在 `/mnt/d` 上，所以它给自己报了 **FAIL**（这条 FAIL 是设计意图，不是 bug）

**→ 部署约束（新增）**：unisolate 与 shim 必须安装在 WSL 原生文件系统
（`/usr/local/lib/…` 之类），**不能放在 `/mnt/*`**。代码在仓库里、部署时复制过去。

**CPU 开销**：shim 跳转 27.5 ms vs 基线 10.5 ms。但 7c 给出的归属分解更准（见 §7c）。

## 六、CPU 轮询超调

语义：轮询 `usage_usec`，**观察到 ≥ 限额就杀**。

| 限额 | 轮询间隔 | 平均超调 | 最大超调 |
|---|---|---|---|
| 100 ms | 5 ms | 8.5 ms | 8.8 ms |
| 100 ms | 10 ms | **12.3 ms** | 12.8 ms |
| 500 ms | 10 ms | 8.1 ms | 11.2 ms |
| 2000 ms | 10 ms | 8.5 ms | 9.8 ms |

最坏 **12.8%**（100 ms 限额 + 10 ms 轮询）。

**设计结论**：

- 14 秒的限额下，10 ms 超调 = **0.07%**，无关痛痒
- 100 ms 的限额下，12.8% 是真实且必须让 Judge 知道的
- 超调**不会随限额变大而变大**（8–13 ms 基本恒定），说明它由轮询间隔主导，不是累积误差

## 七、`cpu.stat` 精度 —— 设计里的假设被推翻了

**原来的假设**（`架构设计.md` §4.3）：cgroup v2 的 rstat 折算会带来 1–10 ms 滞后。

**实测**：烧 50 ms，停火，然后每 10 ms 读一次，连续 600 ms：

```
59 个样本：first -12.64 ms, last -12.64 ms, spread 0.00 ms
```

**600 毫秒里一个数字都没变。没有滞后，没有收敛过程。** 读数是准的。

那 -12.64 ms 是什么？**是归属，不是精度**：

| 量 | 值 |
|---|---|
| 恒定偏差 | 12.64 ms |
| 同一台机器上 `python3 -u -I` 启动 CPU | 10.48 ms |

子进程在**程序开头**才把自己写进 `cgroup.procs`——在那之前的解释器启动 CPU，
永远不会被这个 cgroup 记到。

### 交叉验证（7b）

让子进程先写 cgroup 再干活，跑完用 `wait4` 拿 rusage 对拍：

```
cgroup 105.84 ms  vs  wait4 116.73 ms  (Δ -10.89 ms)
```

残差 10.89 ms ≈ 解释器启动。**方向正确**：cgroup 少算的正好是「进 cgroup 之前」那一段。

### 生产路径（7c）：shim 的归属对不对

```
cgroup 记到 132.29 ms / 整条跳转总 CPU 151.33 ms  = 87%
差额 19.0 ms = shim 自己的启动 + 六步 setup，不计入 Player 限额
```

**符合 `架构设计.md` §3.5 的设计意图**：Player 的 CPU 约等于全额计入，shim 的开销不计给 Player。

**为什么不早一点写 cgroup？** 可以更早（`setsid` 之后立刻写），但收益只有几毫秒，
而 shim 在挂载和写文件阶段还需要 root。当前顺序（S25）是对的，差别留在 setup 内部。

### 对设计的修正

| 原假设 | 实测 | 动作 |
|---|---|---|
| rstat 滞后 1–10 ms | **不存在**（spread 0.00 ms） | 删掉这条顾虑 |
| 轮询间隔要避开滞后 | 滞后不存在，间隔只是超调量 | 取 **10 ms**（超调 8–13 ms） |
| 死后再读一次就准 | ✅ 准，但少算进 cgroup 之前那段 | 保留；并明确「Player 在 cgroup 内启动，故全额计入」 |

**一句话**：cgroup 计时不是「不准」，是「只算它看得到的」。把进程早点放进去，就没有误差。

## 八、同 uid 互见 —— 比预想的严重

攻击者与受害者**都是 uid 999**（第一次跑忘了给受害者降权，测出来是 root 的权限，假阴性）：

| 探测 | 结果 |
|---|---|
| `kill(pid, 0)` | **allowed** |
| `/proc/<pid>/environ` | **可读**（7262 字节） |
| `/proc/<pid>/cmdline` | 可读 |
| `/proc/<pid>/fd/0` `/fd/1` | 可读（`pipe:[…]`） |
| `/proc/<pid>/root` `/cwd` | 可读 |
| **`kill(-1, SIGKILL)`** | **成功** |

`yama ptrace_scope = 1` 只挡 `ptrace` 和部分 `/proc` 访问，**不挡 `kill`**。

### 为什么这条比 `架构设计.md` §5.3 写的更严重

原设计说「A 能杀掉**同场的** B」。实测是：

> **`kill(-1, SIGKILL)` 杀掉 uid 999 拥有的全部进程**

uid 999 是**全局统一**的（S24）。所以一个 Player 能一次性杀掉：

- 同一场评测里的对手
- **同一台机器上、所有评测里的所有 Player**
- 以及它们所有的 Judge 子进程（如果也降权到 999）

这不是「同场互杀」，是**全机通杀**。而且它可读对手的 `environ` 和 `fd`，等于能偷看对手的
输入输出管道。

**Q3 从「要不要接受」变成「不能接受」**：

| 选项 | 现在的评价 |
|---|---|
| a. 接受 | ❌ 一个提交能让整台判题机的所有对局同时崩掉 |
| **b. uid 池** | ✅ 预建 N 个用户（最终定 32 个），每次 spawn 借一个。跨评测、同评测都绝缘 |
| c. PID ns | 仍然不可行（WSL fork 问题） |

**建议改判为 b**，即修订 S24。

> **后续（§十一）**：池不区分「跨评测」「同评测」——每次 `spawn` 借一个，
> 两个 Player 天然拿到两个不同 uid，A 杀不了 B、读不了 B 的管道。
> 之前担心的「同场内共用 uid」不成立。

## 九、对 `架构设计.md` 的修改清单

| # | 位置 | 改动 | 依据 |
|---|---|---|---|
| 1 | §4.3 | **删掉**「rstat 滞后 1–10 ms」；改为「cgroup 计时准确，唯一偏差是进 cgroup 之前的 CPU」 | §7 |
| 2 | §4.3 | 轮询间隔定为 **10 ms**；超调 8–13 ms，写成有界可测 | §6 |
| 3 | §八-1 | 验收标准改为「控制器开在祖先、叶子留给进程」 | §1 |
| 4 | §八-2 | 已测：0.02 ms，**每次新建**，不池化 | §2 |
| 5 | §八-3 | 已测：`cgroup.kill` 清得掉 double-fork + setsid | §3 |
| 6 | §八-4 | 已测：全部成立；`CLONE_NEWIPC` 可用 | §4 |
| 7 | §八-5 | 已测：原生盘 22 ms，`/mnt` 90 ms → **新增部署约束** | §5 |
| 8 | §八-6 | 已测：见上表 | §6 |
| 9 | §八-7 | 已测：无滞后；归属误差 = 启动 CPU | §7 |
| 10 | §八-8 | 已测：**比预想严重**，Q3 改判 uid 池 | §8 |
| 11 | §三 | 新增：**必须装在 WSL 原生盘** | §5 |
| 12 | §5.3 | 重写：`kill(-1)` 全机通杀；uid 池（32 个真用户，60001–60032） | §8、§十一 |
| 13 | §七 Q2 | 关闭：`CLONE_NEWIPC` 已验 | §4 |
| 14 | §七 Q8 | 关闭：嵌套 cgroup 已验，祖先开控制器 | §1 |
| 15 | §七 Q3 | 改建议 b，并注明「同场内共用 uid」是遗留问题 | §8 |

## 十、仍然待测（开发期，不进 Step 0）

| # | 待测 | 何时 |
|---|---|---|
| 1 | 并发 4 个评测时的资源表现 | 有 Sandbox 骨架后 |
| 2 | Player 输出洪泛时的背压行为 | 同上 |
| 3 | `memMb` / `procLimit` 与 `memory.events` 的死因区分 | 实现 `facts()` 时 |
| 4 | ~~同评测内两个 Player 分属不同 uid~~ | ✅ 关闭，见 §十一 |
| 5 | `python3` 之外的 command 白名单扩展 | 加语言时 |
| 6 | Sandbox 崩溃重启后，扫 cgroup 清孤儿的实际效果 | 实现池时 |

---

## 十一、uid 池验证（§八 结论的直接跟进）

§八 测出「同 uid 的 `kill(-1)` 全机通杀」之后，结论是改用 **uid 池**。
这一节是落地方案在真实系统上的验证。

### 11.1 uid 范围

| 项 | 实测 |
|---|---|
| `/etc/login.defs` | `UID_MIN=1000`，**`UID_MAX=60000`** |
| `/etc/passwd` 现有最高 uid | 999（`heurena-runner`）、1000（普通用户）、65534（nobody） |
| ≥ 60000 的条目 | 0（`heurena-runner` 不在这个区段） |

→ **60001–60032** 落在 `useradd` 不会自动分配的区段，且与 systemd `DynamicUser`
（61184 起）不重叠。

### 11.2 `useradd` 陷阱（实测踩到）

```
useradd --uid 60001 --user-group heurena-r00
→ uid=60001(heurena-r00) gid=1000(heurena-r00) groups=1000(heurena-r00)
                              ^^^^ 错！
```

**`--user-group` 从 `GID_MIN`（1000）起找空位，完全不理你给的 `--uid`。**
gid 1000 是普通用户的主组——池用户会和真用户共享组，`gid` 这层隔离失效。

正确写法：

```bash
groupadd --gid 60001 -K GID_MIN=60001 -K GID_MAX=65000 heurena-r00
useradd --no-create-home --shell /usr/sbin/nologin \
        --uid 60001 --gid 60001 \
        -K UID_MIN=60001 -K UID_MAX=65000 heurena-r00
```

`-K` 覆盖范围检查，否则非交互脚本会被 `uid ... outside of UID_MIN and UID_MAX range`
的警告干扰（实测出现过）。

### 11.3 跨 uid 隔离效果

攻击者 **uid 60001** 对三类目标：

| 目标 | `kill(pid, 0)` | `/proc/<pid>/environ` |
|---|---|---|
| 同池邻居 uid 60002 | **`PermissionError`** | **`PermissionError`** |
| 旧统一 uid 999 | **`PermissionError`** | — |
| `/root/.bashrc` | — | `PermissionError` |

**`kill(-1, SIGKILL)` 的边界**（一次跑三个受害者）：

| 受害者 uid | 结果 |
|---|---|
| 60001（攻击者自己） | **死** ✅ 预期 |
| 60002（同池邻居） | **存活** ✅ |
| 999（旧统一 uid，另一个"评测"） | **存活** ✅ |

**结论**：`kill(-1)` 严格限于自己的 uid。uid 池既解决跨评测，也解决同评测内——
这是原方案（只改跨评测）没做到的。

### 11.4 可接受的残留

Player 能读 `/etc/passwd`，看得到池子里有几个用户（实测能看到 2 个）。
但杀不了、读不了那些 uid 的进程——只泄漏「有几个人在跑」，不泄漏代码或数据。

### 11.5 对设计的影响

见 `架构设计.md` §5.3：池 = 32 个真用户，uid/gid 60001–60032，由 unisolate 内部借还，
不进 `spawn` 参数。崩溃恢复靠扫 `cgroupParent` 下的残留 cgroup，不靠内存账本。
