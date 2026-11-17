# Sandbox 架构设计

> 状态：**修订版**（2026-11-17，unisolate 实现完成后回归）
> 日期：2026-11-17（初版 2026-11-16）
> 上游：`决议台账.md`（S1–S26、E8–E15）
> 范围：只设计 `heurena-sandbox` 这一个子项目
> 依赖：**unisolate 已实现**（见 `../unisolate/README.md`）

---

## 零、这份文档改了什么

初版设计建立在三个前提上，**全部已失效**：

| 初版假设 | 现在 | 依据 |
|---|---|---|
| 底层用 **isolate** | 自建 `unisolate` | S23：isolate 在 WSL2 里 SIGSEGV（实测复现） |
| **box 池**、`--box-id`、`--meta` | 不存在这些概念 | 同上 |
| `read` 需要 `timeoutMs` | **`read` 没有超时**，终止交给限额 | unisolate README / 架构设计 §2.2a |
| 沙箱自己管 Player 进程 | **unisolate 管**，沙箱只管 Judge | S21 在 unisolate 里天然成立 |

**初版还能用的部分**：§三 的两条协议形状、§四 的生命周期、§九 的失败分类、
§十 的「明确不做」。这几节只做了与 unisolate 接口对齐的修订。

---

## 一、它是什么

**一个可以被随时接入或拆除的评测执行器。**

对外只有一件事：**收到一个评测包，跑完，给一个结果或者不给。**

它不知道题目、不知道胜负规则、不知道积分。它知道的是：代码、限额、进程、管道、资源用量。

**它和 unisolate 的分工**：

| | unisolate | Sandbox |
|---|---|---|
| 管什么 | 一个 child 的笼子 | 一次评测的全过程 |
| 认识 Judge 吗 | 不认识 | 认识 |
| 认识 Player 吗 | 不认识（它看到的是 child） | 认识（Judge 告诉它） |
| 提供 | `spawn` / `Handle` / `Facts` | 长轮询、RPC、生命周期、清理 |

**Sandbox 不自己 fork 进程**（除了 Judge）。Player 全部经 unisolate 起。

---

## 二、组件

```
┌─ WSL ────────────────────────────────────────────────────────┐
│                                                               │
│  Sandbox（常驻进程，Python，root）                             │
│  ├── 长轮询客户端       → 向 Server 取任务 / 交结果            │
│  ├── Evaluation 管理器  ← 每个原子评测一个实例                  │
│  │     ├── 临时目录 /tmp/heurena/<eval-id>/                    │
│  │     ├── cgroup 子树 /sys/fs/cgroup/unisolate/<eval-id>/     │
│  │     │     └── 内存预算写在这里（评测级）                     │
│  │     ├── Judge 子进程（独立 session，裸跑、受信）            │
│  │     ├── 私有 Unix socket（Judge ↔ Sandbox）                │
│  │     ├── 评测墙钟（到点写 cgroup.kill，Judge 和 Player 一起死）│
│  │     └── unisolate Handle 集合 ← Judge 要的每个 Player       │
│  └── （无 box 池：unisolate 的 uid 池是它自己的内部事务）       │
│                                                               │
└───────────────────────────────────────────────────────────────┘
```

**关键：Sandbox 是唯一持有多有 Handle 的地方。** Judge 只说「跑这个」，
不碰 Handle，也永远不知道 Player 的 pid、uid、cgroup 路径。

---

## 三、两条协议

> ⚠️ **Server ↔ Sandbox 的方向已反转**（2026-11-17 grilling）。
> 完整协议见 **`sandbox-协议设计.md`**，本节只保留结论摘要。

### 3.1 Server ↔ Sandbox —— Sandbox 主动外拨

**Sandbox 没有对外地址，不监听任何端口。** 所有请求由它发起：

```
Sandbox ──GET /api/sandbox/work（长轮询，挂 30 秒）──► Server
        ◄── 200 {evaluationId, key, files, entry, killLimits}
        ──POST /api/sandbox/result {evaluationId, key, ok, outcome}──► Server
```

| 概念 | 语义 |
|---|---|
| **设备 token** | 真凭证。Sandbox 生成，用户手工填进 Server 白名单 |
| **`key`** | 派发时生成，只用于「这一次派发」的对齐。超过 `killLimits.wallMs` 失效 |
| **409 key_expired** | Server 拒绝过期结果 → Sandbox 丢弃（任务已重排） |
| **满载** | 内存预算用完就停止轮询。不请求 = 不接受（并发数由 Sandbox 按预算算，见协议设计 §十） |
| **长轮询断开** | Server 判定 Sandbox 失联的唯一信号 |

**没有心跳接口**：长轮询本身就是存活证明。

**没有远程 kill**：Sandbox 保证自己停得下来（见 §3.2 与协议设计 §五）。

**`killLimits` 怎么落地**：

| 值 | 用在哪 |
|---|---|
| `wallMs` | Sandbox 自己的评测墙钟（到点 `cgroup.kill` + 报 `wall_killed`） |
| `memMb` | 写在 `<eval-id>/` cgroup 上的 `memory.max` |

后者是**评测级预算**，Player 的 `memMb` 是**单个 child 的上限**，层级继承，两者都生效。

**Judge 在评测 cgroup 里面**（2026-11-17 修订）。Sandbox 不需要知道哪个进程是 Judge——
它只把 `killLimits.memMb` 写到评测 cgroup 上，内核负责执行。
Player 的单人上限在叶子层（`spawn.limits.memMb`），与总预算互不干扰。

### 3.2 Judge ↔ Sandbox（私有 Unix socket）

**每个评测一个独立的 socket**，路径通过环境变量传给 Judge：`HEURENA_SOCKET=/tmp/heurena/<eval-id>/rpc.sock`

**为什么不用 stdin/stdout**：Judge 一定会 `print()` 调试，协议走 stdout 会被污染。

#### 消息格式

一行一个 JSON，请求带 `id`，响应带回同一个 `id`。

```jsonc
// 启动一个 Player
→ {"id":1,"op":"spawn",
   "files":{"main.py":"..."},          // 文件名 → 内容，扁平
   "command":["python3","-u","-I","main.py"],
   "limits":{"wallMs":20000,"cpuMs":14000,"memMb":1024,"procLimit":64}}
← {"id":1,"ok":true,"player":"p1"}

// 写 Player 的 stdin
→ {"id":2,"op":"write","player":"p1","data":"8 8\n"}
← {"id":2,"ok":true}

// 读 Player 的 stdout —— 注意：没有 timeoutMs
→ {"id":3,"op":"read","player":"p1","maxBytes":65536}
← {"id":3,"ok":true,"data":"7 8\n","eof":false}

// 等 Player 结束，拿资源数据
→ {"id":4,"op":"wait","player":"p1"}
← {"id":4,"ok":true,"status":"ok","cpuMs":120,"wallMs":130,
   "memPeakKb":23000,"exitCode":0,"signal":null,"stderrTail":"..."}

// 主动杀掉
→ {"id":5,"op":"kill","player":"p1"}
← {"id":5,"ok":true}

// 交结果（评测结束）
→ {"id":6,"op":"finish","outcome":{...}}
← {"id":6,"ok":true}
```

**与初版的三处差异**：

1. `spawn` 不再有 `language` 字段，改成 `command`（unisolate §2.3：加语言 = 笼子零改动）
2. `spawn` 带 `files`（多文件，不是单个 `code` 字符串）
3. `read` **没有 `timeoutMs`**，见下

#### Player 的 status

unisolate 的 `Facts.status` 原样透传，**Sandbox 不加工**：

| status | 含义 |
|---|---|
| `ok` | 正常退出（0） |
| `cpu_exceeded` | 超过 `cpuMs` |
| `wall_exceeded` | 超过 `wallMs` |
| `mem_exceeded` | 内核 OOM 杀掉 |
| `killed` | Judge 主动 kill |
| `nonzero_exit` | 非零退出码 |
| `signaled` | 被信号杀死（不是我们能归因的那种） |
| `internal_error` | unisolate 自己出错 |

**Sandbox 不做任何判定。** `cpu_exceeded` 是不是「输」，由 Judge 决定。

> 初版还有个 `output_exceeded`。**删掉**：输出总量上限归 Sandbox 读端计数，
> 不是一个进程死因。达到上限时 Sandbox 直接 `kill`，Player 的 status 就是 `killed`。

#### `read` 为什么不需要 `timeoutMs`

初版这条写错了。它说「不加超时的话 Judge 会一直等到整个评测的墙钟被杀」——
这只在 Player 永远不会死的前提下成立，而它一定会死：

```
Player 卡住  →  Judge 设的 wallMs 到点  →  unisolate 杀掉它
            →  stdout 关闭  →  read 返回 eof
```

**终止是限额的职责，不是 API 的职责。** 而且限额已经把两种超时都表达完了：

| 想限制什么 | 怎么设 | 超了 Judge 看到 |
|---|---|---|
| 总用时（棋钟式） | 一次 `spawn` 的 `wallMs` = 这位选手的总预算 | `wall_exceeded` |
| 总 CPU | `cpuMs` | `cpu_exceeded` |
| 单步卡死 | 同上——`wallMs` 到点，这一手就永远回不来 | `wall_exceeded` |

**所以 Judge 一行计时代码都不用写。** Player 是一个进程，从开局活到终局，
`wallMs` 就是它的钟。超了 unisolate 杀掉它，`Facts.status` 直接告诉 Judge
是哪种超时。**时间管理整个交给沙箱**，Judge 只读结果。

**唯一的限制**：Judge 不能在 Player「正在想」的时候单独掐掉某一步而不结束它。
但对棋类来说这本来就不需要——**一步超时和全局超时是同一件事**，都是
「这个人用完了自己的时间」。

**因此 RPC 没有 `callerTimeoutMs`**：不需要，限额已经覆盖。

#### Player 的 stderr：转发到 Judge 的 stderr

**Player 的 stderr 不进协议，进日志。**

```
Player stderr ──► unisolate 后台线程 ──► Handle.stderr_stream()
                                          │
                                          ▼
                              Sandbox 按行加 [p1] 前缀
                                          │
                                          ▼
                                   Judge 的 stderr
                                          │
                                          ▼
                              /tmp/heurena/<eval-id>/logs/judge.err
```

**Judge 的代码里看不到它**——只有人去看 `judge.err` 时才看到。这符合
S26（Player 的 stdout 只承载协议、诊断走 stderr），而 Judge 自己的 stderr
本来就是「给人看的」。

**两条独立的数据路径**（unisolate 实测）：

| 用途 | 接口 | 特点 |
|---|---|---|
| 实时转发 | `Handle.stderr_stream()` | 排空式，谁调谁拿走 |
| 事后排查 | `Facts.stderr_tail` | 最后 4 KiB，**永不消耗** |

两者都在 ring buffer 里，都在 4 KiB 处截断。**排空 stream 不会影响 tail**——
这是两件不同的事，给两个不同的读者。

**为什么不做成 RPC 操作**：让 Judge 流式读 Player 的 stderr，等于给它一个
「Player 说了什么」的旁路——而 stderr 是诊断，不是数据。一旦 Judge 能从
stderr 读到东西，就会有人开始用它传业务数据，然后 S26 就形同虚设。
**转发到日志，不给读取接口**，这条线划在这里。

---

## 四、一次评测的生命周期

```mermaid
sequenceDiagram
    participant S as Server
    participant SB as Sandbox
    participant J as Judge
    participant U as unisolate

    SB->>S: GET /api/sandbox/work（长轮询，挂 30 秒）
    S-->>SB: 200 {evaluationId, key, files, entry, killLimits}
    SB->>SB: cgroup.create_group(<eval-id>) + 写 memory.max（Sandbox 自己也在外面）
    SB->>SB: 建临时目录 / 开 socket / 启动评测墙钟
    SB->>J: 启动（独立 session，env 给 socket 路径）
    loop 评测进行中
        J->>SB: spawn / write / read / wait
        SB->>U: unisolate.spawn(cgroup_parent=<eval-id>)
        U-->>SB: Handle + Facts
        SB-->>J: 事实数据（status / 用量）
    end
    J->>SB: finish {outcome}
    SB->>SB: kill 残留 Handle / cgroup.kill（含 Judge）/ 删临时目录
    SB->>S: POST /api/sandbox/result {evaluationId, key, ok, outcome}
    S-->>SB: 200 或 409 key_expired
```

### 结束的四种情形

| 情形 | 谁发现 | Sandbox 做什么 |
|---|---|---|
| Judge 发 `finish` 并退出 | Sandbox | 清理 → 回传 outcome |
| Judge 崩溃（非零退出 / 信号） | Sandbox | 清理 → 回传 `judge_crashed` |
| Judge 超过评测墙钟 | Sandbox | `cgroup.kill` → 清理 → **回传 `wall_killed`** |
| Judge 退出但没发 `finish` | Sandbox | 清理 → 回传 `no_outcome` |

**`wall_killed` 主动上报，不沉默**（2026-11-17 修订）。
原设计说「无返回值，让 Server 心跳超时发现」——那是 Sandbox 被动时代的产物。
现在 Sandbox 一直在轮询、能主动说话，沉默只会让 Server 白等到 key 过期。
**结果照样丢弃，但要告诉 Server 为什么。**

**清理为什么是安全的**：Judge 和所有 Player 都在 `<eval-id>` cgroup 里，
`cgroup.kill` 递归清空整个评测进程树——一次写入，不需要逐个 Handle。

---

## 五、unisolate 接入

### 5.1 每次 spawn 的完整动作

```
① unisolate.spawn(files, command, limits, cgroup_parent=<eval-id>)
     └── 内部做什么，Sandbox 不感知（见 unisolate 文档）
② 返回 Handle（Player 已在跑）
③ Judge 用 write / read / wait / kill / facts
④ handle.close() 或评测结束时统一 close
```

**Sandbox 要做的事只有三件**：调用、映射、清理。

### 5.2 不再有 Step 0 待测项

初版列了三个「必须实测」：`--time` 语义、`--meta` 格式、box 耗时。
**这三个概念都不存在了。** unisolate 的 Step 0 已全部测完
（`../unisolate/docs/Step0-实测报告.md`，34 项断言）。

Sandbox 自己的待测项见 §十一。

### 5.3 stdin/stdout 怎么接

```
Judge 的 write() → Sandbox → Handle.write() → Player 的 stdin
Judge 的 read()  → Sandbox ← Handle.read()  ← Player 的 stdout
```

**两跳**（Player → unisolate → Sandbox → socket → Judge）。五子棋这种文本协议完全无感。

**stderr 不经过 Judge**：unisolate 后台读走，只留最后 4 KiB，存在
`Facts.stderr_tail` 里。Judge 想要时从 `wait` 的返回里拿。

---

## 六、限额

| 层 | 谁设 | 谁执行 | 超了 |
|---|---|---|---|
| Player CPU | Judge（`spawn.limits.cpuMs`） | unisolate 监督线程（轮询 `cpu.stat`） | `cpu_exceeded` |
| Player 墙钟 | Judge（`spawn.limits.wallMs`） | unisolate 监督线程（deadline） | `wall_exceeded` |
| Player 内存 | Judge（`spawn.limits.memMb`） | **内核** `memory.max` | `mem_exceeded` |
| Player 进程数 | Judge（`spawn.limits.procLimit`） | **内核** `pids.max` | spawn 失败 / 被杀 |
| **Evaluation 内存** | **Sandbox**（`killLimits.memMb`） | **内核**，写在 `<eval-id>/` 上 | 内核挑一个 child 杀 |
| **Evaluation 墙钟** | **Sandbox**（`killLimits.wallMs`） | Sandbox 自己计时 → `cgroup.kill` | `wall_killed`（主动上报） |

**注意：Judge 自己没有 CPU 限制。** 它唯一的约束是评测墙钟。Judge 如果空转，
就是烧到墙钟为止——这是 S22 第②层的设计意图。

**评测级内存预算的语义**（unisolate 架构设计 §4.5）：父 cgroup 的
`memory.max` 压住所有子级总和。超了内核挑一个 child 杀，**不保证是罪魁祸首**。
这是上层预算设计的问题，unisolate 和 Sandbox 都不兜。

---

## 七、并发

| 项 | 值 | 理由 |
|---|---|---|
| 同时评测数 | **4**（可配） | 4 × 2 Player = 8 个 slot，unisolate 池有 16 |
| 每评测最大 Player 数 | **8** | 防止 Judge 写错循环 spawn |
| unisolate uid 池 | **16** | 8 局并发 × 2，剩 8 个给拆除中的评测 |

**为什么 16 够**：对战时一个评测只有 2 个 Player。16 = 8 个并发评测。
池耗尽时 unisolate 抛干净的 `SpawnError(no_free_uid)`，Sandbox 转成
`spawn_failed` 返回给 Judge。

**并发数可配**：`UNISOLATE_POOL_SIZE` 环境变量。

---

## 八、目录与清理

```
/tmp/heurena/<eval-id>/
  judge.py            ← 评测包解开的文件
  player_a.py
  rpc.sock            ← Judge ↔ Sandbox
  logs/
    judge.out         ← Judge 的 stdout（含 print 调试）
    judge.err
```

**cgroup 侧**：

```
/sys/fs/cgroup/unisolate/<eval-id>/          ← Sandbox 建，写 memory.max
  ├── host-<token>/                          ← unisolate 建（每个宿主进程一个）
  │     └── child-<pid>-<n>/                 ← 每个 Player
  └── ...（Judge 不在 cgroup 里）
```

**评测结束（无论成败）→ 两样都删**：

1. `cgroup.remove_tree(<eval-id>)` —— 递归 kill + 删目录
2. `rm -rf /tmp/heurena/<eval-id>/`

删之前如果失败，把 `judge.err` 尾部带进错误信息返回给 Server。

**为什么两套清理都存在**：unisolate 保的是「**宿主进程**死了，它的 child 也死」；
Sandbox 保的是「**这次评测**结束了，它的一切都消失」。前者是最后一道防线，
后者是正常路径。两者互不替代。

---

## 九、失败分类

返回给 Server 的 `error.kind`：

| kind | 触发 |
|---|---|
| `judge_crashed` | Judge 非零退出或被信号杀 |
| `no_outcome` | Judge 正常退出但没发 `finish` |
| `bad_outcome` | Judge 的 outcome 不是合法 JSON / 超过大小上限 |
| `spawn_failed` | unisolate 起不来（池耗尽 / 系统错误 / 建笼失败） |
| `internal_error` | Sandbox 自己出错 |

**「评测被安全墙钟杀掉」不在这张表里**——那种情况没有响应。

`spawn_failed` 的 `detail` 里带 unisolate 的结构化原因，例如
`setup_failed: resolve-command: /work/main.py: not executable (mode 444)`。
**不要把裸异常字符串塞进去**——Judge 需要能读懂。

---

## 十、明确不做

| 不做 | 原因 |
|---|---|
| 认识题目 / 规则 / 胜负 | 黑箱（S2） |
| 便利函数（`run_game` 之类） | S18：开放性留给 Judge |
| 保存历史 / 重跑 | 无状态 |
| 自己管理 WSL | S14：用户手动 |
| 消息队列 / 持久化 | 内存里跑，掉了就掉了 |
| **自己管 Player 进程** | unisolate 管（S21 在那里天然成立） |
| **输出总量上限** | Judge 的 `read` 循环自己计数；Sandbox 只在读端计量 |

---

## 十一、风险

| # | 风险 | 影响 | 应对 |
|---|---|---|---|
| 1 | **并发时的 CPU 开销** | 16 个监督线程 × 100 Hz ≈ 1.2% 单核 | 实测过，可接受；`cpuMs` 没设的 child 完全不轮询 |
| 2 | WSL 内存上限（默认 50%） | 4 并发评测可能 OOM | 配 `.wslconfig` 的 `memory=` |
| 3 | Judge 写错导致死循环 spawn | 池耗尽 | 每评测 Player 数上限；`SpawnError` 是干净错误 |
| 4 | 协议阻塞导致死锁 | 评测卡死到墙钟 | **`read` 的阻塞由 Player 的 `wallMs` 解除**（§3.2） |
| 5 | Player 输出洪泛 | 撑爆 Sandbox 内存 | `read` 有 `maxBytes`；Sandbox 在读端计总量 |
| 6 | **评测级内存预算杀错对象** | 一个 Player 吃爆，另一个被误杀 | 已知语义；预算设计是上层的事 |
| 7 | socket 上的大 `outcome` | 撑爆内存 | 大小上限 + 流式校验 |

---

## 十二、执行步骤

unisolate 已完成（S1–S9，171 单测 + 38 端到端 + 60 验收）。
Sandbox 从零开始：

| # | 步骤 | 验收 |
|---|---|---|
| 1 | Sandbox 骨架：长轮询客户端 + 评测目录 + Judge 启动 | 能从 Server 取到任务并跑一个 `print("hi")` 的 Judge |
| 2 | 协议层：Unix socket + JSON 消息 | Judge 能发 `finish`，Sandbox 收到 |
| 3 | unisolate 接入：`spawn` 映射 | Judge 能起一个 Player 并拿到 `Facts` |
| 4 | 管道：`write` / `read` / `wait` / `kill` | 双向对话跑通 |
| 5 | 评测墙钟 + cgroup 子树 | 死循环 Judge 被杀，无响应 |
| 6 | 并发与清理 | 4 个评测同时跑，互不干扰，零残留 |
| 7 | 端到端：五子棋 Judge + 两个假 Player | 返回胜负 |

---

## 十三、待确认

| # | 问题 | 结论 |
|---|---|---|
| 1 | 并发数 4 起步 | ✅ 可以；池有 16，能扩到 8 |
| 2 | 临时目录 `/tmp/heurena/` 还是挂到 Windows 侧 | ✅ `/tmp`（9p 慢 4 倍，实测） |
| 3 | ~~box 复用还是每次新建~~ | ✅ **问题消失**：unisolate 没有 box |
| 4 | Judge 的 stdout 日志保留多久 | ✅ 保留到下次评测开始 |
| 5 | ~~`callerTimeoutMs` 要不要加进 RPC~~ | ✅ **不加**：`wallMs` / `cpuMs` 已经覆盖两种超时（§3.2） |
| 6 | ~~`stderrTail` 要不要透传给 Judge~~ | ✅ **不走协议，转发到 Judge 的 stderr**（§3.2） |
