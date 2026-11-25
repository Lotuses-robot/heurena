# 决策：isolate 还是 nsjail

> 2026-11-25。用户接受 root。二选一。
>
> **结论：isolate。** 不是因为功能更强，是因为 **nsjail 在 Ubuntu 24.04 上装不到**，
> 而 isolate 已经装好且实测通过。

---

## 零、决定性事实

### nsjail 不在 Ubuntu 仓库里

```
$ apt-cache policy nsjail
（空——没有任何版本）
```

Ubuntu 24.04 从不打包 `nsjail`。要装只能：

- 从源码编译（要 `libseccomp-dev`、`protobuf`、`bison`、`flex`、`libnl3`……）
- 或者用第三方 PPA / 自己维护 deb

**而 isolate 是 Ubuntu 官方包**（`ii isolate 2.7 amd64`），而且**已经装了**：

```
-rwsr-xr-- 1 root isolate 63992 /usr/bin/isolate
isolate:100000:65536            ← /etc/subuid 已配
```

**setuid 位正确，uid 池已配。** 开箱可用。

### 这一条就够了

其他的差异都是次要的。**一个装不上的东西，功能再强也没用。**

---

## 一、但功能上也要说清楚

### isolate 的 CPU 限制是正确的（实测）

**这是 Heurena 最看重的口径**，因为题面写的是「10 秒 **CPU** 时间，不是墙上时钟」。

```
烧 CPU 10 秒，--time=2            → 2.10 s 被杀（累计 CPU）
sleep 5 秒，--time=2              → 5.01 s 正常结束（不烧 CPU 不算）
sleep 5 秒，--time=2 --wall-time=1 → 1.00 s 被杀（墙钟独立）
```

**三个结果都符合预期。** `--time` 是纯 CPU 累计，`--wall-time` 是独立墙钟。

**对照我们现在的 `unisolate`**：也是 cgroup 的累计 CPU（`cpu.stat usage_usec`），
口径一样。**所以迁移不会改变题面对玩家的承诺。**

### isolate 的其他限制（`isolate --help`）

| 项 | 选项 | 对应我们的 |
|---|---|---|
| 累计 CPU | `--time=<秒>` | `cpuMs` |
| 墙钟 | `--wall-time=<秒>` | `wallMs` |
| 内存 | `--cg-mem=<KB>`（要 `--cg`） | `memMb` |
| 进程数 | `--processes[=N]`（要 `--cg`） | `procLimit` |
| 文件大小 | `--fsize=<KB>` | 我们没有 |
| 工作目录 | `--chdir` / `--dir` | `/work` |
| 环境变量 | `-E` | 固定环境 |

**四个限制全有，加一个我们没有的 `--fsize`。**

### 双玩家交互实测通过

```
round 0: A said 'got a0'   B said 'got b0'
round 1: A said 'got a1'   B said 'got b1'
round 2: A said 'got a2'   B said 'got b2'
4.24 ms/轮
```

**不写 `--stdin/--stdout` 时它继承父进程 fd。** judge 居中转发——正是我们的形状。

### 编译/运行两阶段：isolate 有，但要调

**实测撞到的问题**：

| 问题 | 真相 |
|---|---|
| `--dir=box=.:rw` 报错 | 右边必须是绝对路径或 `./`，写 `./box` |
| `--dir=...:ro` 报错 | **没有 `ro`**——只读是默认，`rw` 是开关 |
| `--cg-mem=4096` 内存不够 | **单位是 KB**，4096 = 4 MB |
| `--run` 位置 | 必须在 `--dir` **之前** |
| `--init` 要带 `--cg` | 否则后面 `--run --cg` 报「不兼容的 cgroup 模式」 |
| **`cannot find 'ld'`** | **默认的 `--dir` 规则不够 g++ 用**，要加 `--dir=/usr --dir=/lib --dir=/lib64` |

**最后一条是实质工作**：isolate 默认只挂 `bin dev lib lib64 proc tmp usr`，
但 g++ 需要 `ld` 和一堆库路径，要逐个验证。

**这和我们现在 `languages.py` 里那条 g++ 命令一样**——也是调出来的。

---

## 二、isolate 的劣势（要认）

| 项 | 代价 |
|---|---|
| **必须 setuid root** | 而 `CLAUDE.md` 写着「不需要 root 是这个组件的卖点」 |
| **box 目录在 `/var/lib/isolate/<id>`** | 要管理 box id 的分配和清理 |
| **一个 box 同时只能跑一个 `--run`** | 双玩家就要两个 box id |
| **编译要额外挂目录** | 上面那六条坑 |
| **没有「运行两个进程」的原语** | judge 自己连（能行，但要多写胶水） |

### root 这条要展开

**现在的 `heurena-sandbox` 不以 root 运行**——这是它相对其他 OJ 的优势。
换成 isolate 之后：

- `heurena-sandbox` 进程仍然是普通用户
- 但它**调用 setuid 的 `/usr/bin/isolate`**，后者提权
- 所以**攻击面从「沙箱进程」转移到「isolate 的 setuid 二进制」**

**isolate 的 setuid 审计情况**：IOI 用了十几年，CMS 生产跑着。
但它确实是一个 setuid root 的 C 程序——**任何一个漏洞都是提权**。

**用户说接受 root。** 那这条就是已知代价，不是阻塞。

---

## 三、如果选 nsjail，能得到什么

（理论上，因为装不上）

| 项 | nsjail | isolate |
|---|---|---|
| 配置 | protobuf 配置文件 | 命令行参数 |
| 双玩家 | 原生支持（它就是设计来包任意进程的） | 调用者连 |
| 编译/运行分开 | 两次调用 | 两次 `--run` |
| CPU 限制 | `--rlimit_cpu`（RLIMIT_CPU） | `--time`（也是 RLIMIT_CPU + cgroup） |
| spawn | 10 ms | **2.4 ms** |
| **安装** | **要编译** | **apt 一行** |

**`--rlimit_cpu` 和 `--time` 是同一种东西**（`RLIMIT_CPU`），精度都是秒级信号。
isolate 额外用 cgroup 的 `cpu.stat` 做累计——**比 nsjail 更准**。

**所以功能上 isolate 不输，而安装和启动速度都更好。**

---

## 四、决策

**选 isolate。**

理由按重要性：

1. **装的到**（nsjail 装不到，这一条压倒一切）
2. **CPU 口径实测正确**（`--time` 累计、`--wall-time` 独立）
3. **spawn 2.4 ms**（比现在的 22 ms 快 9 倍）
4. **双玩家实测通过**（4.24 ms/轮）
5. **IOI 生产用了十几年**

**但要接受三个代价**：

- setuid root（你已接受）
- 编译要调 `--dir` 规则（一次性工作）
- **现有的 7066 行 + 400 个测试要重新审视**

---

## 五、如果真要做，怎么迁移

**不是「替换 unisolate」，是「换掉 unisolate 的实现，保留 heurena-sandbox 的接口」**。

```
现在：
  heurena-sandbox → unisolate.spawn() → shim.py（自己 setuid + namespace + cgroup）

换成：
  heurena-sandbox → isolate --run（setuid 二进制做同样的事）
```

**`heurena-sandbox` 的 RPC 协议不用改**（`spawn` / `write` / `read_line` /
`kill` / `wait` / `finish`），因为 isolate 也能开管道。

**要重写的是 `unisolate` 这一层**：

| 现在 | 换成 |
|---|---|
| `shim.py`（手工 setuid + mount + cgroup） | `isolate --run` 的参数 |
| `uidpool.py`（自己管 uid） | isolate 自己管（`/etc/subuid`） |
| `supervisor.py`（自己轮询 cpu.stat） | isolate 自己管 + 读它的 stderr |
| `cgroup.py`（自己建 cgroup） | `--cg` 让 isolate 建 |

**保留**：

- `heurena-sandbox` 的协议和调度
- judge 的接口（`rpc_client.py`）
- 题包格式

**估计**：`unisolate` 的 2 个大文件（`shim.py` 366 行 + `api.py` 500+ 行）
变成 ~300 行的 isolate 包装。**总代码量减少，但测试要重写。**

---

## 六、还没验的（迁移前必须验）

| 项 | 状态 |
|---|---|
| **128 MB 的 model.bin 能不能送进 box** | 未测。isolate 的 box 是宿主目录，理论上能 |
| **g++ 的完整 `--dir` 规则** | **未测通**——我只撞到了 `cannot find 'ld'` |
| `--cg-mem` 和我们的 512 MB/玩家怎么对应 | 要验 |
| **两个 box 加起来的资源** | isolate 的 `--cg` 是 per-box，我们的是一个评测一个 cgroup |
| WSL 里 `--cg` 需不需要额外配置 | 部分验了（`--cg --init` 成功） |
| setuid isolate 在 WSL 里稳不稳 | 要长时间跑 |

**第二条是最大的未知**：在 isolate 里把 g++ 跑通，可能要挂 10 个以上目录。

---

## 七、我的建议

**先做一个 spike：在 isolate 里把 g++ 编译 + 运行跑通，并且能送 64 MiB 文件进去。**

如果这个 spike 过了，迁移值得做。如果过不了（比如 `--dir` 规则太大导致
启动慢，或者文件送不进去），那就不换。

**在 spike 之前不要动生产。**

理由：`cannot find 'ld'` 这个错误说明 isolate 的默认目录规则和
「在沙箱里编译」这个用法不完全匹配。**这是唯一的实质风险，要先排除。**