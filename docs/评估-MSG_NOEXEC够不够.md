# 评估：`MSG_NOEXEC` 够不够限制选手权限

> 2026-11-25。结论：**不够，而且它不可能单独够。**
>
> 但这不代表现在很差——**很多限制已经在了**，只是没写在一处。

---

## 零、先看现在有什么

`unisolate` 已经做了这些（`shim.py`、`uidpool.py`、`config.py`）：

| 机制 | 挡住了什么 | 证据 |
|---|---|---|
| **独立 uid**（每玩家一个，池 16–32） | 玩家之间互杀、读对方 `/proc/<pid>/environ`、`kill(-1)` | `uidpool.py:1-9` 的注释写得很清楚 |
| **`CLONE_NEWNS`** | 挂载。`/mnt /root /home /tmp /dev/shm` 被换成空 tmpfs | `shim.py:225-241` |
| **`CLONE_NEWNET`** | 网络 | `shim.py:226` |
| **`CLONE_NEWIPC`** | SysV IPC / 共享内存 | `shim.py:227` |
| **`MSG_NOSUID` / `MSG_NODEV`** | setuid 二进制、设备文件 | `shim.py:240,244` |
| **cgroup `memMb` / `cpuMs` / `pids.max`** | 内存、CPU、进程数 | `supervisor.py`、`api.py:441` |
| **输入文件 0444** | 改自己的源码 | `shim.py:255` |

**这已经比我一开始以为的强。** 上一份文档说「`/proc` 全可见」是对的，
但**玩家之间的隔离是靠 uid 做的，不是靠 PID 命名空间**——这是个有效的设计。

---

## 一、实测：现在的清单

`server/tools/dev/probe_permission_inventory.py`，以沙箱的普通 uid 运行：

| 能力 | 结果 |
|---|---|
| 读工作目录的文件 | ✅ **必需** |
| 写工作目录 | ✅ **必需**（编译产物） |
| 建子目录 | ✅ |
| chmod 自己的文件 | ❌ `PermissionError` |
| 读 `/etc/passwd` | ✅（能读，但内容无害） |
| 读 `/proc/self/environ` | ✅（自己的） |
| **列出 `/proc`（看到 530 个进程）** | ✅ **这是个泄漏** |
| **读 `/proc/1/cmdline`** | ✅ **能看到宿主进程的命令行** |
| `fork` | ✅ **必需**（编译） |
| `system()` / `exec /bin/sh` | ✅ **必需**（编译） |

**注意最后两行**：编译必须能 fork 和 exec。**这不是权限漏洞，是功能需求。**

（网络那两行在真沙箱里被 `CLONE_NEWNET` 挡住，探针里能看到是因为它不在 namespace 里。）

---

## 二、`MSG_NOEXEC` 到底解决什么

### 它解决

**「往 `/tmp` 写一个脚本，然后执行它」**——实测现在能做：

```
wrote /tmp/.../staged.sh: OK
executed it as uid 65534: exit=0
output: STAGED_BINARY_RAN
```

加上 `MSG_NOEXEC` 之后这条断了。

### 它不解决

| 事 | 为什么 |
|---|---|
| **写** | `noexec` 和写无关。加了之后照样能写 `/tmp`、`/work` |
| **`/work` 里的执行** | `/work` 必须可执行（玩家的程序在那跑） |
| **解释器执行任意内容** | `exec(open("model.bin").read())`——不 fork、不 execve |
| **`/proc` 可见性** | 完全无关 |
| **fork / exec** | 完全无关，也**不能**管（编译要） |

---

## 三、所以「限制选手权限」到底要什么

**先问清楚要防的是什么。** 三个不同的目标，答案完全不同：

### 目标 A：防「提交 A，运行 B」

**`MSG_NOEXEC` 只堵了一条路。** 还有：

| 路径 | `MSG_NOEXEC` 管吗 |
|---|---|
| 写 `/tmp/x.c` → `gcc -o /tmp/x` → 执行 | ✅ 管（不能执行） |
| 写 `/work/x.c` → `gcc -o /work/x` → 执行 | ❌ **不管**（`/work` 要可执行） |
| `exec(open("model.bin").read())`（Python） | ❌ 不管 |
| C++ 程序自己 `mmap` + 跳转（JIT 式） | ❌ 不管 |

**要做到「提交的就是运行的」，只有两条**：
1. **C/C++ 链 seccomp 守卫**（实测有效，但拦 `clone` = 不能开线程）
2. **定义语义 + 赛后公开 `model.bin`**（荣誉制，和 `human` 赛道同一个模式）

`MSG_NOEXEC` **只是抬高门槛**，不是答案。

### 目标 B：防「选手搞坏平台」

**已经防得很好了**：

- 内存、CPU、进程数（cgroup）
- 网络（NEWNET）
- 宿主目录（空 tmpfs）
- 互杀（独立 uid）

**`MSG_NOEXEC` 在这里的价值**：防止选手在 `/tmp` 存一个持久化的小工具，
跨 spawn 复用。但 `/tmp` 在 namespace 里，spawn 结束就没了——**所以这个价值很小**。

### 目标 C：防「选手看到不该看的」

**`/proc` 可见性**。这个 `MSG_NOEXEC` 完全不解决。

**两个可能的补法**（都没测）：

| 方法 | 成本 | 风险 |
|---|---|---|
| `hidepid=2` 挂 `/proc`（isolate 就是这么做的） | 一行 mount 选项 | **全局生效**，影响宿主 |
| `CLONE_NEWPID` | 改 unisolate 核心 | `procLimit` 依赖没有 PID namespace（S78），要重做 |

---

## 四、直接回答

### 「`MSG_NOEXEC` 足够限制选手的权限吗？」

**不够。** 但它的定位应该改一下：

**它不是「权限限制」的主要手段，它是「抬高隐藏代码门槛」的一小块。**

而且**它现在做的，`/work` 那条更宽的路已经绕过去了**：

```
写 /work/x.c  →  gcc -o /work/x  →  /work/x
```

`/work` 可写又可执行，`MSG_NOEXEC` 管不到。

**所以单独加 `MSG_NOEXEC` 的收益，比我一开始说的小。**

### 那真正该做什么

按「防的是什么」排：

| 目标 | 最有效的手段 | 状态 |
|---|---|---|
| **防藏代码** | C/C++ seccomp 守卫 + 赛后公开 | **未做，值得做** |
| **防看到宿主进程** | `hidepid=2` 或 PID namespace | 未做，成本不同 |
| **防写** | 两次 spawn + 持久 box + `MS_RDONLY` | 执行层重构 |
| **抬高门槛** | `MSG_NOEXEC` | 一行，收益小 |

### 我的建议

**别把 `MSG_NOEXEC` 当「限制权限」的答案。** 它是四件事里最弱的一件。

**优先级应该反过来**：

1. **赛后公开 `model.bin`** —— 零成本，直接消掉「藏代码」的动机
2. **C/C++ seccomp 守卫** —— 实测有效，真正实现权限分离
3. `hidepid=2` —— 一行，但要测会不会影响宿主
4. `MSG_NOEXEC` —— 有一行成本，收益最小

---

## 五、一个必须说清楚的事实

**「只给读不给写」做不到。** 两个理由，都实测过：

1. **C++ 编译必须写**（`g++ -o prog` 要往目录写）
2. **`/work` 必须可执行**（程序在那跑）

**能做到的是**：「编译期可写可执行，运行期只读」——
那需要两次 spawn + 持久 box，是执行层重构。

**而这两件事，isolate 都不做**——它把编译放在沙箱外面。

---

## 六、还没验的

| 项 | 状态 |
|---|---|
| `hidepid=2` 在 WSL 里能不能挂 | 未测 |
| seccomp 守卫在真沙箱里（cgroup + unisolate）的表现 | 未测，只在普通进程里验过 |
| seccomp 拦 `clone` 之后 `pthread_create` 会不会崩 | 未测（大概率会） |
| 两次 spawn 共享持久 box 的完整方案 | 只设计了，没实现 |

---

## 附：实测命令

```sh
# 现在能做哪些事
python3 server/tools/dev/probe_permission_inventory.py

# 能不能写脚本再执行
python3 server/tools/dev/probe_staged_exec.py

# 编译需要什么权限
python3 server/tools/dev/probe_readonly_work.py

# 只读 mount 是不是真的内核级
python3 server/tools/dev/probe_readonly_mount.py
```