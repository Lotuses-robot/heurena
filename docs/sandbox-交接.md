# heurena-sandbox 交接

> 日期：2026-11-17
> 状态：**设计完成，可以开工**
> 上一个 agent 已完成协议设计；本文档是给下一个 agent 的入口

---

## 一、你要做什么

实现 `Heurena/heurena-sandbox/`，一个**独立的 Python 子项目**。

它的职责一句话：**收到一个评测包，跑完，交一个结果，或者交一个失败原因。**

它**不认识**题目、规则、胜负、积分。它知道的是：代码、限额、进程、管道、资源。

---

## 二、先读什么（顺序不能变）

| # | 文件 | 为什么 |
|---|---|---|
| 1 | `docs/sandbox-协议设计.md` | **唯一的协议权威**。先读术语表，再读全文 |
| 2 | `docs/sandbox-架构设计.md` | 组件、生命周期、限额、失败分类 |
| 3 | `docs/决议台账.md` §三（S1–S51） | 所有沙箱相关的决议，标注了哪些是「外部契约」 |
| 4 | `unisolate/CLAUDE.md` | 你依赖的底层工具——**它的铁律你不必遵守，但必须知道它怎么工作** |
| 5 | `unisolate/README.md` | `spawn` / `Handle` / `Facts` 的确切签名 |

**不要读** `unisolate/src/` 的实现细节，除非你遇到接口问题。
它是一个已完成、已测试（182 单测）的黑箱。

---

## 三、你不需要做的工作

| 不做 | 谁做了 |
|---|---|
| 进程隔离、cgroup、setuid | **unisolate**（已完成） |
| 内存/CPU/进程数限额的执行 | **unisolate** |
| 用户账号、rating、队列 | Server（另一个 agent / 未开工） |
| 五子棋 Judge 的写法 | 用户自己写 |
| 前端 | 未开工 |

**你只做中间那一层**：协议、生命周期、清理、Judge 的启动与监管。

---

## 四、核心设计（必须理解的五件事）

### 1. 协议方向是反的

```
❌ 旧：Server ──POST /evaluate──► Sandbox
✅ 新：Sandbox ──GET /work（长轮询）──► Server
        Sandbox ──POST /result──────► Server
```

**Sandbox 不监听任何端口。** 它跑在 WSL 里，没有对外地址。

### 2. Sandbox 保证自己停得下来

这是整个设计成立的前提，也是**协议里没有远程 kill 的原因**。

| 层 | 怎么停 |
|---|---|
| Judge 卡死 | 评测墙钟到点 → `cgroup.kill`（递归，Judge 和 Player 一起死） |
| Player 卡死 | unisolate 的 `wallMs` / `cpuMs` |
| Sandbox 崩了 | unisolate 的 watchdog，200 ms 内 child 全死 |

### 3. 一个评测 = 一个 cgroup，Judge 在里面

```
/sys/fs/cgroup/unisolate/<eval-id>/     ← Sandbox 建，写 memory.max
  ├── Judge（裸跑，受信）
  └── Player × N（unisolate 建的叶子 cgroup）
```

**内存两层**：外层 `killLimits.memMb`（Server 给的评测总量），内层 `spawn.limits.memMb`（Judge 给的单个 Player 上限）。

**Sandbox 不做分配审计**——Judge 分超了是它的 bug，靠内层 OOM 兜底。

### 4. 并发数不是常量

```
可用 = WSL 总量 − 系统余量
已占用 = 在跑评测的 killLimits.memMb 之和
不够 → 停止长轮询（不请求 = 不接受）
拿到超预算的任务 → 拒收，回 insufficient_memory
```

### 5. 两层失败，两种处理

| 谁 | 例子 | Server 看到 |
|---|---|---|
| **Judge 失败** | 崩溃、没发 finish、outcome 不合法、超墙钟 | `POST /result {ok:false, error:{kind}}` |
| **整个评测失败** | Sandbox 自己崩了 | 长轮询断开 → key 过期 → 重排 |

---

## 五、执行步骤（一步一个审查单元）

| # | 做什么 | 验收 |
|---|---|---|
| 1 | 包骨架 + 配置 + 启动入口 | `python -m heurena_sandbox --help` |
| 2 | 长轮询客户端：连 Server、取任务、交结果 | 能从假 Server 取到任务并回传 |
| 3 | 评测生命周期：建目录 / 建 cgroup / 起 Judge / 等结束 | 能跑一个 `print("hi")` 的 Judge |
| 4 | RPC 层：Unix socket + JSON 行协议 | Judge 能 `finish`，Sandbox 收到 |
| 5 | unisolate 接入：`spawn` / `read` / `write` / `wait` / `kill` | Judge 能起一个 Player 并拿到 `Facts` |
| 6 | 评测墙钟 + `cgroup.kill` + `wall_killed` | 死循环 Judge 被杀，Server 收到失败 |
| 7 | 清理：`cgroup.remove_tree` + 删目录 + 启动时全删 | 零残留 |
| 8 | 预算与并发：拒绝超预算任务 | 预算不足时不轮询 |
| 9 | 端到端：五子棋 Judge + 两个假 Player | 返回 `{"result": "a_win"}` |

**每步做完即停，等待审查。**

---

## 六、必须遵守的硬约束

| 约束 | 后果 |
|---|---|
| **不监听端口** | 协议方向反了，整个设计不成立 |
| **Judge 在 cgroup 里** | 内存无人管，可能拖垮整个 WSL |
| **Sandbox 不做分配审计** | 越权，Judge 的分配是 Judge 的事 |
| **`killLimits.memMb` 原样写，不乘余量** | 与 Server 的语义不一致 |
| **启动时全删残留** | unisolate 的 `sweep_orphans` 只管 `child-*` / `host-*`，不管 `<eval-id>` |
| **`outcome` ≤ 1 MB，只校验不解析** | 越权 |
| **RPC 的 `data` 严格 UTF-8** | 非法字节 = 协议违规，要明确报错 |
| **RPC 客户端由 Sandbox 提供** | 放进评测临时目录，与 `judge.py` 并列 |

---

## 七、测试要求

参考 unisolate 的标准：

- **真跑，不 mock 内核**
- 用户会**逐行审查**关键模块
- 代码要能被人读懂，不为自动化牺牲可读性

至少覆盖：

| 场景 | 断言 |
|---|---|
| 正常评测 | outcome 原样传回 |
| Judge 崩溃 | `kind: judge_crashed` |
| Judge 死循环 | 墙钟到点 → `kind: wall_killed` |
| Judge 不发 finish | `kind: no_outcome` |
| outcome 超 1 MB | `kind: bad_outcome` |
| Judge 分超内存 | 内层 OOM → Judge 读到 `Facts.status` |
| 启动时有残留 | 全删干净 |
| 预算不足 | 不轮询 / 拒收 |

---

## 八、已知的未定项（不影响开工）

| # | 问题 | 什么时候需要 |
|---|---|---|
| 1 | 五子棋 `outcome` 附带的详情字段 | 写 Judge 时 |
| 2 | 黑先白后是否交换 | 写 Judge 时（**影响公平性**：如果 A 总是先手，rating 会偏向主动匹配的人） |
| 3 | `judge.py` 和 Player 文件的命名约定 | 写 Judge 时 |
| 4 | Server 侧的一切 | 不在本项目范围 |

---

## 九、当前仓库状态

```
Heurena/
├── CLAUDE.md                    协作纪律
├── docs/
│   ├── 决议台账.md               S1–S51（沙箱）、E8–E15（限额）、L32–L45（对局流程）
│   ├── sandbox-协议设计.md       ← 你的主要参考
│   └── sandbox-架构设计.md       ← 组件与生命周期
├── unisolate/                   已完成的底层工具（182 单测全绿）
└── （heurena-sandbox/ 待你创建）
```

**最新提交**：`4f415e8`

---

## 十、给下一个 agent 的第一句话

> 先把 `docs/sandbox-协议设计.md` 的术语表和 §一（为什么反过来）读两遍。
> 如果读完觉得「为什么不让 Server 主动连 Sandbox」，说明还没理解前提——
> **Sandbox 在 WSL 里，没有对外地址**。
