# Sandbox 协议设计

> 状态：**待审查**（2026-11-17，grilling 轮次产出）
> 关系：`sandbox-架构设计.md` 的**协议部分被本文取代**。架构与组件仍以那份为准。
> 关键变化：**通信方向全部反过来**——Sandbox 没有对外地址，只能主动外拨。

---

## 零、术语

| 词 | 含义 |
|---|---|
| **outcome** | Judge 交给 Server 的「判决书」，例如 `{"winner": "player_a"}`。Sandbox 原样转发，不解析 |
| **key** | Server 派发任务时生成的临时标识，只用于「这一次派发」的对齐。超时即失效 |
| **长轮询** | Sandbox 发一个请求，Server 没任务时挂住最多 30 秒再返回 |
| **RPC 客户端** | Judge 用来跟 Sandbox 通信的小库（约 100 行）。**它由 Sandbox 提供**，起 Judge 时放进该次评测的临时目录 |
| **evaluationId** | 一次原子评测的标识，由 Server 生成 |
| **`Facts`** | unisolate 返回的进程事实：状态、CPU 时间、墙钟、峰值内存、退出码 |
| **cgroup** | Linux 的资源限额机制。Sandbox 用它给每次评测划一块内存预算 |

---

## 一、为什么反过来

原设计假设 Server 能 `POST /evaluate` 到 Sandbox。但 Sandbox 跑在 WSL 里，
没有对外域名，也没有固定可达地址。

于是所有发起方向反转：

```
原：Server ──派发──► Sandbox ──心跳──► Server ──结果──►
现：Sandbox ──长轮询取任务──► Server
    Sandbox ──POST 结果──────► Server
```

**Server 永远不会主动连 Sandbox。** 这消掉了整个「反向控制」的问题：
不需要远程 kill、不需要心跳、不需要 Sandbox 监听端口。

---

## 二、身份：设备 token

Sandbox 启动时读本机设备信息，生成一个 token，**由用户手工填进 Server 配置**。

```
Sandbox 启动
  ├── 读 machine-id / 主机名 / 首次安装时间
  ├── 生成 token（用户可见，`unisolate-sandbox --show-token`）
  └── 用户把这个 token 贴进 Server 的 sandbox 白名单
```

**定位：真凭证，不是身份标识。** 等价于密码——泄漏就算泄漏。
（这是用户的选择；纯 hash 只能挡「误连」，挡不住「知道主机名的人」。）

所有请求带 `Authorization: Bearer <token>`。Server 只接受白名单里的 token。

---

## 三、Server 侧 API

### 3.1 取任务（长轮询）

```
GET /api/sandbox/work
Authorization: Bearer <token>
```

- 有任务 → **200**，立即返回
- 无任务 → **挂住最多 30 秒**，到时 **204**，Sandbox 立刻重发

```jsonc
// 200
{
  "evaluationId": "eval-7f3a",
  "key": "k-9d2c",                 // 本次派发的对齐键
  "files": { "judge.py": "...", "player_a.py": "..." },
  "entry": "judge.py",
  "killLimits": { "wallMs": 30000, "memMb": 2048 }
}
```

**一请求带回代码包**，不再二次拉取。

**`killLimits` 的两个数字，语义不同：**

| 字段 | 含义 | 执行者 |
|---|---|---|
| `killLimits.memMb` | **整个评测的总内存上限**（Judge + 所有 Player 合计） | 内核，写在评测 cgroup 上 |
| `killLimits.wallMs` | **整个评测的墙钟** | Sandbox 自己计时 |

Judge 和 Player 都在同一个评测 cgroup 里，所以 Judge 的内存也算进总预算。
Sandbox 不需要知道哪个进程是 Judge——它只负责把数字写到 cgroup 上。

### 3.2 交结果

```
POST /api/sandbox/result
Authorization: Bearer <token>

{ "evaluationId": "eval-7f3a", "key": "k-9d2c",
  "ok": true, "outcome": {...}, "usage": {"wallMs": 2140} }
```

**`outcome` 是 Judge 的判决书**，内容由题目类型决定（五子棋是
`{"winner": "player_a", "reason": "five_in_a_row"}`）。

| 约束 | 值 | 谁校验 |
|---|---|---|
| 合法 JSON | 必须 | Sandbox |
| 大小 | **≤ 1 MB** | Sandbox |
| 语义 | Sandbox 不看不猜 | — |

超限 → Sandbox 回 `bad_outcome`，不发给 Server。

三种响应的含义完全不同：

| 响应 | 含义 | Sandbox 做什么 |
|---|---|---|
| **200** | 收下了 | 结束 |
| **409 key_expired** | 这次派发已作废 | **丢弃结果**，记日志 |
| **5xx / 网络错误** | 暂时不行 | 指数退避重试：1/2/4/8/16 秒，最多 5 次 |

### 3.3 连接唯一性

**一个 token 同一时刻只允许一个长轮询。**

第二个带同一 token 的请求到达时，Server **拒掉旧的那个、接受新的**。
理由：旧的十有八九卡死了（网络中断后 TCP 未及时关闭）。新连接能正常服务，
才说明这台机器还活着。

---

## 四、key 的生命周期

```
Server 派发任务          → 生成 key，开始计时
                       ↓
    Sandbox 跑完 → POST /result ──► key 有效？ ──是──► 落库
                                       │
                                       否
                                       ↓
                                  409，丢弃
```

**失效条件只有一个：超过 `killLimits.wallMs`。** 两边用同一个数字，不需要额外消息。

**为什么选这个数字**：Sandbox 保证自己在这个时间内结束（它自己的墙钟）。
超过这个时间还没回结果，说明 Sandbox 已经出事了——Server 不该再等。

---

## 五、Sandbox 侧的自保

这是整个设计能成立的前提：**Sandbox 保证自己停得下来。**

| 层 | 机制 | 超时后 |
|---|---|---|
| Judge 卡死 | 评测 cgroup 的 `cgroup.kill`（递归，连同所有 Player） | 全部杀死 |
| Judge / Player 内存 | `killLimits.memMb` 写在评测 cgroup 上（总量） | 内核 OOM kill |
| 评测墙钟 | Sandbox 自己计时，到点杀 | 杀完 → `POST result{ok:false, kind:"wall_killed"}` |
| Player 卡死 | unisolate 的 `wallMs` / `cpuMs` | 由 Judge 读 `Facts.status` 判定 |
| Sandbox 自己崩 | unisolate 的 watchdog（200 ms 内 child 全死） | Server 靠长轮询断开发现 |

**Server 不需要任何远程 kill 机制。** 这是协议里没有反向控制的原因。

---

## 六、失败分类（Sandbox → Server）

```jsonc
{ "ok": false, "error": { "kind": "...", "detail": "..." } }
```

| kind | 触发 | Server 该做什么 |
|---|---|---|
| `judge_crashed` | Judge 非零退出或被信号杀 | 记失败，可重试 |
| `no_outcome` | Judge 正常退出但没发 `finish` | 同上 |
| `bad_outcome` | outcome 不是合法 JSON / 超大小 | 同上 |
| `wall_killed` | 评测墙钟杀了整次评测 | 同上（**主动报，不沉默**） |
| `internal_error` | Sandbox 自己出错 | 同上，但要查日志 |

**`wall_killed` 从「无返回值」改成「主动报失败」**：原设计（S22）说安全限制触发时
不返回任何东西，让 Server 靠心跳超时发现。现在 Sandbox 一直在轮询、能主动说话，
沉默只会让 Server 白等到 key 过期。**结果照样丢弃，但要告诉 Server 为什么。**

---

## 七、Judge ↔ Sandbox（不变的部分）

私有 Unix socket，一行一个 JSON。这部分原设计成立，只有两处修订：

| 项 | 决定 |
|---|---|
| `write` / `read` 的 `data` | **严格 UTF-8**。非法字节 → 明确的 RPC 错误（Player 输出非法字节是协议违规） |
| `SpawnError.reason` | **保留四个值**（`no_free_uid` / `setup_failed` / `cgroup_exists` / `cgroup_io`），Judge 能区分「等会儿再试」和「永远不行」 |

`files` 的体积上限由 Sandbox 在入口处校验：**64 MB**（含 JSON 开销）。

---

## 八、三次失败的重叠区

```
Sandbox 存活          Sandbox 崩溃 / WSL 关闭
─────────────────     ────────────────────────
结果正常回传          长轮询断开 → Server 发现
评测超墙钟 → 主动报    key 过期 → 任务重排
```

**Sandbox 崩溃时不需要清理**：unisolate 的 watchdog 200 ms 内杀死所有 child；
残留的 `<eval-id>` cgroup 和临时目录由**下次启动时的清扫**处理。

---

## 九、残留清理（启动时）

```python
# Sandbox 启动时执行，没有例外
rm -rf /tmp/heurena/*                    # 所有评测目录
sweep /sys/fs/cgroup/unisolate/*         # 所有 <eval-id> 子树
```

**为什么可以无脑全删**：启动这一刻不可能有正在跑的评测——有的话就是上一次的
残留。unisolate 的 `sweep_orphans` 只清 `child-*` / `host-*`，`<eval-id>` 这层归 Sandbox 管。

---

## 十、并发与预算

**并发数不写死，由 Sandbox 按内存预算自己算。**

```
可用内存 = WSL 总量 - 给系统留的余量（比如留 1 GB）
已占用   = 所有在跑评测的 killLimits.memMb 之和
可再接   = 可用内存 - 已占用 >= 新任务的 killLimits.memMb
```

**没有余量就停止长轮询。** 不请求 = 不接受，不需要 429。
Server 侧看到的是「没有 Sandbox 在等」，任务自然留在队列里。

**拿到一个超过剩余预算的任务 → 拒收**，回 `insufficient_memory`，
让 Server 重派。不硬接——硬接的结果是几个评测一起 OOM。

**Sandbox 不做分配审计。** 它只看 `killLimits.memMb`（Server 给的承诺），
不累计 Judge 实际申请了多少。Judge 把 Player 的 `memMb` 加超了，那是 Judge 的
bug，由内层内核 OOM 兜底。

---

## 十一、超时链（完整）

| 层 | 超时值 | 谁执行 | 触发后 |
|---|---|---|---|
| Player CPU | `spawn.limits.cpuMs` | unisolate | Judge 读 `Facts.status` 判负 |
| Player 墙钟 | `spawn.limits.wallMs` | unisolate | 同上 |
| **评测总内存** | `killLimits.memMb` | 内核（评测 cgroup） | 杀掉其中某个进程 → 该次评测失败 |
| **评测墙钟** | `killLimits.wallMs` | **Sandbox** | `cgroup.kill` → `wall_killed` → key 失效 |
| **key** | 同 `killLimits.wallMs` | **Server** | 过期 → 重排 |
| 长轮询 | 30 秒 | Server | 204 → Sandbox 重连 |

**注意后两层用的是同一个数字**（`killLimits.wallMs`）。Sandbox 和时间赛跑：
它必须在 Server 判定 key 失效之前把结果送到。**所以两者的计时起点必须一致**
——都从 Server 派发那一刻算起。Sandbox 在收到任务时用 `Date` 头或响应里的
`dispatchedAt` 校准。

---

## 十二、明确不做

| 不做 | 原因 |
|---|---|
| Server 主动连 Sandbox | Sandbox 没有对外地址 |
| 远程 kill / 取消指令 | Sandbox 自己保证停得下来 |
| 心跳接口 | 长轮询本身就是存活证明 |
| Sandbox 监听端口 | 同上 |
| 派发去重 | 用户决定：过期结果丢弃即可，多跑一遍可接受 |
| 无限重试结果 | 5 次退避后放弃；Server 不在时结果本来也接不了 |
