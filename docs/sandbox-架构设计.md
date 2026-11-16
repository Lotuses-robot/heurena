# Sandbox 架构设计

> 状态：**待审查**（详细设计，未动代码）
> 日期：2026-11-16
> 上游：`决议台账.md`（S1–S22、E8–E15）
> 范围：只设计 `heurena-sandbox` 这一个子项目

---

## 一、它是什么

**一个可以被随时接入或拆除的评测执行器。**

对外只有一件事：**收到一个评测包，跑完，给一个结果或者不给。**

它不知道题目、不知道胜负规则、不知道积分。它知道的是：代码、限额、进程、管道、资源用量。

---

## 二、组件

```
┌─ WSL ───────────────────────────────────────────────────┐
│                                                          │
│  Sandbox（常驻进程，Python）                              │
│  ├── HTTP 入口        ← Server 发任务 / 收结果            │
│  ├── Evaluation 管理器 ← 每个原子评测一个实例              │
│  │     ├── 临时目录 /tmp/heurena/<eval-id>/               │
│  │     ├── Judge 子进程（独立 session）                   │
│  │     ├── 私有 Unix socket（Judge ↔ Sandbox）           │
│  │     ├── 墙钟监督（到点杀整棵树）                        │
│  │     └── isolate 子进程（每个 Player 一个）              │
│  └── Box 池           ← isolate box-id 分配与回收         │
│                                                          │
└──────────────────────────────────────────────────────────┘
```

**关键：Sandbox 是唯一持有 isolate 进程句柄的地方。** Judge 只说「跑这个」，不碰 isolate。

---

## 三、两条协议

### 3.1 Server ↔ Sandbox（HTTP）

```jsonc
POST /evaluate
{
  "evaluationId": "eval-7f3a",
  "files": {                        // 评测包：文件名 → 内容
    "judge.py": "...",
    "player_a.py": "...",
    "player_b.py": "..."
  },
  "entry": "judge.py",              // 公开入口（S4）
  "killLimits": {                   // 安全限制（S22 第②层）
    "wallMs": 30000,
    "memMb": 2048
  }
}
```

响应二选一：

```jsonc
// 正常结束
200 { "ok": true, "outcome": { ...opaque... }, "usage": { "wallMs": 2140 } }

// 失败
200 { "ok": false, "error": { "kind": "judge_crashed", "detail": "..." } }
```

> `outcome` 对 Sandbox 完全不透明。它只做两件事：**保证是合法 JSON**、**限制大小**（防 Judge 返回 10 GB）。

**心跳**：评测进行中，Sandbox 每 10 秒向 Server 发一次 `POST /heartbeat {evaluationId}`。这个方向是 Sandbox → Server（因为 Server 要知道「活着」）。

### 3.2 Judge ↔ Sandbox（私有 Unix socket）

**每个评测一个独立的 socket**，路径通过环境变量传给 Judge：`HEURENA_SOCKET=/tmp/heurena/<eval-id>/rpc.sock`

**为什么不用 stdin/stdout**：Judge 一定会 `print()` 调试。协议走 stdout 会被污染。

**为什么每个评测一个 socket**：天然隔离，一个 Judge 碰不到别人的 socket。

#### 消息格式

一行一个 JSON，请求带 `id`，响应带回同一个 `id`。

```jsonc
// 启动一个 Player
→ {"id":1,"op":"spawn","code":"...","language":"python",
   "cpuMs":14000,"wallMs":20000,"memMb":1024,"procLimit":64}
← {"id":1,"ok":true,"player":"p1"}

// 写 Player 的 stdin
→ {"id":2,"op":"write","player":"p1","data":"8 8\n"}
← {"id":2,"ok":true}

// 读 Player 的 stdout
→ {"id":3,"op":"read","player":"p1","maxBytes":65536,"timeoutMs":5000}
← {"id":3,"ok":true,"data":"7 8\n","eof":false}

// 等 Player 结束，拿资源数据
→ {"id":4,"op":"wait","player":"p1"}
← {"id":4,"ok":true,"status":"ok","cpuMs":120,"wallMs":130,
   "memKb":23000,"exitCode":0}

// 主动杀掉
→ {"id":5,"op":"kill","player":"p1"}
← {"id":5,"ok":true}

// 交结果（评测结束）
→ {"id":6,"op":"finish","outcome":{...}}
← {"id":6,"ok":true}
```

#### Player 的 status（Sandbox 只报事实）

| status | 含义 |
|---|---|
| `ok` | 正常退出 |
| `cpu_exceeded` | 超过 `cpuMs` |
| `wall_exceeded` | 超过 `wallMs` |
| `mem_exceeded` | 超过 `memMb` |
| `output_exceeded` | 输出超过上限 |
| `nonzero_exit` | 非零退出码 |
| `signaled` | 被信号杀死 |
| `internal_error` | isolate 自身出错 |

**Sandbox 不做任何判定。** `cpu_exceeded` 是不是「输」，由 Judge 决定。

#### `read` 为什么需要 `timeoutMs`

Player 可能只是 `sleep()`——CPU 用量是 0，但游戏卡住。

不加超时的话，Judge 会一直等到整个评测的墙钟被杀。加了超时，Judge 能自己决定「这人超时了，判负」。

**这是必须的，不是可选的。**

---

## 四、一次评测的生命周期

```mermaid
sequenceDiagram
    participant S as Server
    participant SB as Sandbox
    participant J as Judge
    participant I as isolate

    S->>SB: POST /evaluate
    SB->>SB: 建临时目录 / 开 socket / 分配 box 池
    SB->>J: 启动（独立 session，环境变量给 socket 路径）
    loop 评测进行中
        SB->>S: POST /heartbeat（每 10 秒）
        J->>SB: spawn / write / read / wait
        SB->>I: isolate --run
        I-->>SB: 进程输出 + --meta
        SB-->>J: 事实数据
    end
    J->>SB: finish {outcome}
    SB->>SB: 杀残留进程 / 回收 box / 删临时目录
    SB-->>S: 200 {ok, outcome, usage}
```

### 结束的四种情形

| 情形 | 谁发现 | Sandbox 做什么 |
|---|---|---|
| Judge 发 `finish` 并退出 | Sandbox | 清理 → 返回 outcome |
| Judge 崩溃（非零退出 / 信号） | Sandbox | 清理 → 返回 `judge_crashed` |
| Judge 超过安全墙钟 | Sandbox | **杀整棵树 → 不返回结果** → Server 心跳超时回收 |
| Judge 退出但没发 `finish` | Sandbox | 清理 → 返回 `no_outcome` |

**第三种是唯一「没有响应」的情况**——这是刻意设计（S22）。

---

## 五、isolate 接入

### 5.1 每次 spawn 的完整动作

```
① 从 box 池取一个 box-id
② isolate --box-id=N --init
③ 把 Player 代码写进 box 目录，权限设为可读
④ isolate --box-id=N --time=<cpu秒> --wall-time=<墙钟秒> \
        --mem=<MB> --processes=<N> --meta=<文件> \
        --run -- python3 main.py
⑤ 读 --meta 文件 → 转成 status/cpuMs/wallMs/memKb/exitCode
⑥ isolate --box-id=N --cleanup
⑦ box-id 归还池
```

### 5.2 两个必须验证的点（Step 0）

| # | 待验证 | 为什么 |
|---|---|---|
| 1 | `--time` 到底是 CPU 时间还是墙钟 | 决定严格限制怎么设 |
| 2 | `--meta` 的确切字段名与格式 | 决定解析代码怎么写 |
| 3 | box 初始化 + 清理的真实耗时 | 决定要不要复用 box |

**这三个没测过，设计里不能写死。**

### 5.3 stdin/stdout 怎么接

isolate 的 `--run` 继承父进程的 stdio。所以：

```
Sandbox 起 isolate 子进程（stdin=PIPE, stdout=PIPE）
  ↓
Judge 的 write() → Sandbox → isolate 的 stdin → Player
Judge 的 read()  → Sandbox ← isolate 的 stdout ← Player
```

**数据要多走两跳**（Player→isolate→Sandbox→socket→Judge）。五子棋这种文本协议完全无感，但这是设计上的已知代价。

---

## 六、限额

| 层 | 谁设 | 怎么执行 | 超了 |
|---|---|---|---|
| Player CPU | Judge（`spawn.cpuMs`） | isolate `--time` | 返回 `cpu_exceeded` |
| Player 墙钟 | Judge（`spawn.wallMs`） | isolate `--wall-time` | 返回 `wall_exceeded` |
| Player 内存 | Judge（`spawn.memMb`） | isolate `--mem` | 返回 `mem_exceeded` |
| Player 进程数 | Judge（`spawn.procLimit`） | isolate `--processes` | spawn 失败 / 被杀 |
| **Evaluation 墙钟** | **Sandbox** | 自己计时，到点杀 Judge 的整个 session | **无返回值** |
| Evaluation 内存 | Sandbox | 可选：cgroup 限制整个评测 | 杀树 |

**注意：Judge 自己没有 CPU 限制。** 它唯一的约束是评测墙钟。Judge 如果空转，就是烧到墙钟为止——这是 S22 第②层的设计意图。

---

## 七、并发

| 项 | 建议值 | 理由 |
|---|---|---|
| 同时评测数 | **4** | 每个评测最多 2 个 Player + 1 个 Judge；WSL 内存 8 GB 下安全 |
| 每评测最大 Player 数 | **8** | 防止 Judge 写错循环 spawn 一万次 |
| box-id 池 | 与并发数匹配 | isolate 支持 0–999 |

**并发数要可配置**，因为以后换机器要调。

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

**评测结束（无论成败）→ 整个目录删除。** 删之前如果失败，把 `judge.err` 尾部带进错误信息返回给 Server。

---

## 九、失败分类

返回给 Server 的 `error.kind`：

| kind | 触发 |
|---|---|
| `judge_crashed` | Judge 非零退出或被信号杀 |
| `no_outcome` | Judge 正常退出但没发 `finish` |
| `bad_outcome` | Judge 的 outcome 不是合法 JSON / 超过大小上限 |
| `spawn_failed` | isolate 起不来（box 耗尽 / 系统错误） |
| `internal_error` | Sandbox 自己出错 |

**「评测被安全墙钟杀掉」不在这张表里**——那种情况没有响应。

---

## 十、明确不做

| 不做 | 原因 |
|---|---|
| 认识题目 / 规则 / 胜负 | 黑箱（S2） |
| 便利函数（`run_game` 之类） | S18：开放性留给 Judge |
| 保存历史 / 重跑 | 无状态 |
| 自己管理 WSL | S14：用户手动 |
| 消息队列 / 持久化 | 内存里跑，掉了就掉了 |

---

## 十一、风险

| # | 风险 | 影响 | 应对 |
|---|---|---|---|
| 1 | isolate 参数与 `--meta` 格式未实测 | 解析错误 → 数据全错 | **Step 0 必须实测** |
| 2 | box 初始化耗时未知 | 50 次 spawn 可能慢 | Step 0 测；必要时复用 box |
| 3 | WSL 内存上限（默认 50%） | 4 并发评测可能 OOM | 配 `.wslconfig` 的 `memory=` |
| 4 | Judge 写错导致死循环 spawn | box 耗尽 | 每评测 Player 数上限 |
| 5 | 协议阻塞导致死锁 | 评测卡死到墙钟 | `read` 必须带超时 |
| 6 | Player 输出洪泛 | 撑爆 Sandbox 内存 | `read` 有 `maxBytes`；输出总量上限 |

---

## 十二、执行步骤（待批准后）

| # | 步骤 | 验收 |
|---|---|---|
| **0** | **isolate 实测探针**：装 isolate、测 `--time` 语义、`--meta` 格式、box 耗时 | 打印真实数据，据此修正设计 |
| 1 | Sandbox 骨架：HTTP 入口 + 评测目录 + 进程启动 | 能跑一个 `print("hi")` 的 Judge |
| 2 | 协议层：Unix socket + JSON 消息 | Judge 能发 `finish`，Sandbox 收到 |
| 3 | isolate 接入：`spawn` 跑通 | 能跑一个 Player 并拿到资源数据 |
| 4 | 管道：`write` / `read` / `wait` / `kill` | 双向对话跑通 |
| 5 | 安全墙钟：到点杀整棵树 | 死循环 Judge 被杀，无响应 |
| 6 | 并发与清理 | 4 个评测同时跑，互不干扰 |
| 7 | 端到端：五子棋 Judge + 两个假 Player | 返回胜负 |

---

## 十三、待你确认

1. **并发数 4** 起步，可以吗？
2. **临时目录在 `/tmp/heurena/`**，还是想放别处（比如挂载到 Windows 侧方便看）？
3. **box 复用还是每次新建**——这个我想等 Step 0 测完耗时再定，可以吗？
4. **Judge 的 stdout 日志**要不要保留到评测结束后一段时间（方便排查），还是立刻删？
