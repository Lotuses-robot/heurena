# CLAUDE.md — unisolate

**给一段代码 + 一组限额，关进笼子跑，返回事实。**

独立工具，不是 heurena 的组件（heurena-sandbox 只是第一个消费者）。
公开 API 用中性词：**child**（被关的进程）/ **caller**（调用方）。
不认识玩家、裁判、胜负、积分。

当前状态：**已交付**。211 单测 + 38 e2e + 61 验收断言，`install.sh` 可装。

---

## 铁律

全部来自实测。**违反任何一条都会让设计失效**——不是风格问题。

| # | 铁律 | 为什么 |
|---|---|---|
| 1 | 六步顺序固定：`unshare → mount → cgroup → setuid → exec` | 降权后没有 `CAP_SYS_ADMIN`，顺序反了必失败 |
| 2 | **不用 `preexec_fn`**，用 shim 进程做六步 | 多线程 fork 只复制调用线程，锁状态被复制、持有者消失 → 子进程挂死 |
| 3 | cgroup 控制器开在**祖先**，叶子不放控制器 | `subtree_control` 非空的 cgroup 不能放进程 → `EBUSY` |
| 4 | 必须装在 **Linux 原生盘**，不许 `/mnt/*` | 9p 文件系统：90 ms vs 22 ms，每次 spawn 都付 |
| 5 | `read` / `write` **都不带超时**；终止由限额保证 | 超时是第二套终止机制，会让半写状态泄漏给调用方 |
| 6 | `wallMs` / `memMb` **必填**；`cpuMs` / `procLimit` 可选 | 墙钟是唯一能杀「不动也不烧 CPU」的 child 的东西 |
| 7 | 父进程**不留管道副本**；child 不继承 watchdog 写端 | 否则 child 死了也等不到 EOF / EPIPE，读到天荒地老 |
| 8 | **不用 `PR_SET_PDEATHSIG`** | 信号在「父线程」死亡时发不是父进程 → 线程池 worker 退出会误杀 |
| 9 | uid 池由 unisolate **内部借还**，不进 `spawn` 参数 | 调用方不该知道它存在；同场两个 child 也天然不同 uid |
| 10 | 测试**真跑、以 root、不 mock 内核** | 这个项目的价值就在真行为；mock 把最该验的换成假设 |

依据见 §指针。

---

## 项目地图

### 文档（已存在）

| 文件 | 性质 |
|---|---|
| `docs/架构设计.md` | **唯一权威设计**（定稿）。接口、限额语义、隔离范围、决议 |
| `docs/实现计划.md` | S1–S8 步骤、五个接口细节 D1–D5、风险表 |
| `docs/Step0-实测报告.md` | 实测数据（34 项断言）。数字以这份为准 |
| `docs/测试报告.md` | 隔离栈前置调研（WSL 能力边界） |

⚠️ `docs/probe.py` / `docs/probe_step0.py` / `docs/shim_probe.py` 是
**一次性探针，不是产品代码**。产品 shim 在 `src/unisolate/shim.py`，
由 `shim_probe.py` 演化而来——**不要去改探针**。

### 代码

| 文件 | 职责 |
|---|---|
| `src/unisolate/__init__.py` | 公开面：`spawn` / `prepare` / `pool` / 异常 |
| `src/unisolate/api.py` | `spawn()` 与 `Handle`——**唯一对外入口** |
| `src/unisolate/shim.py` | root 运行，六步后 exec（安装在原生盘的副本） |
| `src/unisolate/watchdog.py` | death-pipe：宿主死了就 kill 自己的子树 |
| `src/unisolate/_watchdog_host.py` | watchdog 的宿主侧：每进程一个，持有写端 |
| `src/unisolate/cgroup.py` | 建树 / 开控制器 / 写限额 / kill / 读用量 / 清孤儿 |
| `src/unisolate/uidpool.py` | uid 借还 + 建账户 |
| `src/unisolate/supervisor.py` | 监督线程：轮询 + 判定死因 + 杀 |
| `src/unisolate/facts.py` | `Status` 枚举 + `Facts` / `ReadResult` |
| `src/unisolate/errors.py` | `SetupError` / `SpawnError` / `ChildGone` |
| `bin/unisolate-check` | 只读自检（九项，含真 shim 冒烟） |

`tests/`：`test_config` / `test_cgroup` / `test_uidpool` / `test_shim` /
`test_watchdog` / `test_api` / `test_edges` / `test_realistic` /
`run_shim_e2e`。共 182 个单测 + 38 个端到端 + 60 个验收断言。

---

## 工作流程

### 九步（一步一个审查单元，禁止一次改一大片）

| # | 做什么 | 状态 |
|---|---|---|
| S1 | 包骨架 + `install.sh` + 自管理 | ✅ |
| S2 | `cgroup.py` + 25 个测试 | ✅ |
| S3 | `uidpool.py` + 24 个测试 | ✅ |
| S4 | `shim.py` 边界 + 27 个测试 | ✅ |
| S5 | `api.py` / `Handle` / `supervisor` + 34 个测试 | ✅ |
| S6 | 限额竞争与 CPU 超调精度 | ✅ |
| S7 | `watchdog.py`：宿主死亡兜底 | ✅ |
| S8 | 管道与交互边角 | ✅ |
| S9 | README + 文档回归 | ✅ |

**全部完成。** 现在的状态是「可以用」，不是「做完了」——
已知限制在 README 的 Known limits 里。

### 开发循环

```bash
# 改完 shim.py 必须重装（shim 是 root 拥有、装在原生盘的副本）
cd <repo> && sudo ./install.sh

# 自检（只读）：九项，含冒烟测试
sudo unisolate-check

# 单元测试：在 WSL 里跑（包依赖 Linux 的 pwd/cgroup）
wsl -d Ubuntu-24.04 --user root -- bash -c \
  'cd /mnt/d/.../unisolate && python3 -m unittest discover -s tests -v'
```

⚠️ **仓库可以放在 `/mnt`，安装目标不行。** `install.sh` 会拒绝把包装到 9p 上。
⚠️ **别用 `cp -r src dst` 更新安装副本**——目标已存在时 `cp` 会嵌套而不是覆盖。
用 `install.sh`（它先 `rm -rf` 再拷）。

### 协作纪律

- 用户会**逐行审查**关键模块，代码要能被人读懂，不要为自动化牺牲可读性
- 交付时说清「为什么这样写」，不只给结果
- 遇到不确定的设计选择**停下来问**，不要自己发挥

---

## 已知陷阱

写代码时一定会撞到，先知道先躲开：

1. **父进程留着管道副本** → child 死了 EOF 也不来，`read` 永久阻塞（实测撞过一次，29 秒）
2. **watchdog 写端被 child 继承** → 永不触发；必须 `close_fds=True` + `pass_fds=(读端,)`
3. **watchdog 自己会死**（OOM 等）→ 每次 `spawn` 时 `poll()` 一次，死了重启
4. **监督线程与 `read` 抢 fd / `waitpid`** → `waitpid` 只由监督线程调；`read` 只用 `select`
5. **shim 失败只给 exit 90** → 必须走专用 fd 上报结构化错误
6. **池耗尽 / cgroup 残留** → 明确 `SpawnError(reason=...)`，不抛裸 `OSError`
7. **`memory.peak` 可能缺**（较旧内核）→ 缺文件就退回 `memory.current` 快照
8. **关管道竞态**（EPIPE / EAGAIN）→ 先 `select` 探，吞 `BrokenPipeError` 标 `eof`
9. **`cpu.stat` 少算「进 cgroup 之前」的 CPU** → shim 在 exec 前写 `cgroup.procs` 规避
10. **`cgroup.kill` 是异步的** → 写完 `cgroup.procs` 还是满的，`rmdir` 会 `EBUSY`；
    `kill()` 默认等到空
11. **`cgroup` 控制器只在父级写过之后才出现** → 自己 `mkdir` 的树没有 `memory.max`，
    用 `create_group` 而不是 `os.makedirs`
12. **「死」不等于「从 /proc 消失」** → 僵尸还回答 `kill(pid, 0)`；用 `cgroup.procs` 判断
13. **忘了 `memory.swap.max=0` 预算就形同虚设** → child 靠换页绕过 `memory.max`，
    `oom_kill` 永远是 0。用 `set_budget()` 而不是手写 `memory.max`
14. **`Handle.wait()` 不能有超时** → 它等的是 child，不是 teardown。曾经误用
    `REAP_TIMEOUT_S`（5 秒），任何跑超过 5 秒的 child 都会抛 `RuntimeError`
15. **watchdog 必须一个 subtree 一个进程** → 一个 watchdog 只守一个目录。
    曾经只守第一个 `cgroup_parent`，其余 parent 下的 child 在宿主死后
    以满速永远活着（限额全失效）

---

## 指针

**设计权威（铁律的依据）**——`docs/架构设计.md`

| 铁律 | 章节 |
|---|---|
| 六步顺序 | §3.2 |
| 不用 `preexec_fn` | §3.1 |
| 控制器开在祖先 | §4.2「cgroup 层级」 |
| 必须装原生盘 | §3.6 |
| `read`/`write` 无超时 | §2.2a |
| `wallMs`/`memMb` 必填 | §2.3、§4.2 |
| 不留管道副本 | §2.2b、§4.5 |
| 不用 `PDEATHSIG` | §2.2c |
| uid 池内部借还 | §5.3 |
| 真跑不 mock | `docs/实现计划.md` §五 |

**实测数据** → `docs/Step0-实测报告.md`（超调 8–13 ms、cgroup 建销 0.02 ms、
shim 跳转 22 ms、`cpu.stat` 无 rstat 滞后、`kill(-1)` 全机通杀）

**接口细节 D1–D5** → `docs/实现计划.md` §三

**明确不做**：长驻服务、跨进程协议、消息分帧、多语言（v1 只有 `python3`）、
seccomp、自己管 WSL、输出总量上限（归调用方）
