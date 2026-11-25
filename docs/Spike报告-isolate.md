# Spike 报告：isolate 能不能承载 Heurena 的评测

> 2026-11-25。用户说「用上 isolate 之后可以借它的原语来设计一个评测架构，
> 而不是复用 unisolate」。**先验证 isolate 的原语够不够撑起一个评测。**

---

## 零、结论

**能，而且比预期干净。** 四件核心能力全部实测通过：

| # | 能力 | 结果 |
|---|---|---|
| 1 | **在盒子里编译** | ✅ 加了 `-E PATH` 之后 g++ 正常 |
| 2 | **运行期只读** | ✅ `--dir=box=` 删默认 + 裸规则 |
| 3 | **运行期禁 fork/exec** | ✅ `--processes=1` 直接堵死 |
| 4 | **两个盒子 + judge 中转** | ✅ 3 轮全对 |
| 5 | **64 MiB 文件进盒子** | ✅ 读到了 67108864 字节 |

**但有一个反直觉的地方，是整个方案的钥匙**：

> **isolate 的 box 默认是读写的。** 只读不是「什么都不给」，
> 而是「先删掉默认规则，再加一条不带 `rw` 的」。

---

## 一、原语清点

### 1.1 限制：四个都有，加一个我们没有的

| 我们现在的 | isolate 的 | 实测 |
|---|---|---|
| `cpuMs` | `--time=<秒>` | ✅ **累计 CPU**，`sleep` 不计 |
| `wallMs` | `--wall-time=<秒>` | ✅ 独立墙钟 |
| `memMb` | `--cg-mem=<KB>` | 要 `--cg`；**单位是 KB** |
| `procLimit` | `--processes[=N]` | 要 `--cg`；**`--processes=1` 连 fork 都禁** |
| （没有） | `--fsize=<KB>` | 单文件大小上限 |

### 1.2 `--meta`：结构化的结果

```
time:0.012
time-wall:0.013
max-rss:10476
csw-voluntary:6
csw-forced:2
cg-mem:4328
exitcode:0
```

**这几乎就是我们现在 `facts` 的全部内容**：
`cpuMs` / `wallMs` / `memPeakKb` / `exitCode`。

**少的是**：`signal`（被杀时的信号）、`status`（ok/timeout/oom 的分类）、
`stderrTail`。前两个 isolate 会写到 stderr（`OK (...)` / `Time limit exceeded`
/ `Command exited with non-zero status`），要解析。

**多的是**：`cg-mem`（cgroup 实测内存，比 `max-rss` 准）、上下文切换次数。

### 1.3 盒子是持久的，`--cleanup` 才删

实测：`--run` 里写的 `survivor` 在 `--run` 结束后还在。

**这是编译/运行两阶段的基础。**

### 1.4 一个盒子同时只能跑一个 `--run`

实测：第二个 `--run` 报 `This box is currently in use by another process`。

**所以两个玩家必须用两个 box id。**

---

## 二、五条实测，逐条说明

### 2.1 在盒子里编译：缺的是 PATH，不是目录

**症状**：`collect2: fatal error: cannot find 'ld'`，即使挂了 `/usr /lib /lib64`。

**诊断**：

```
$ isolate --run -- /usr/bin/env
LIBC_FATAL_STDERR_=1                    ← 这就是全部环境

$ isolate --run -- /bin/ls -la /usr/bin/ld
lrwxrwxrwx ... /usr/bin/ld -> x86_64-linux-gnu-ld     ← 文件在
$ isolate --run -- /usr/bin/ld --version
GNU ld (GNU Binutils for Ubuntu) 2.42                 ← 能跑
```

**原因**：`collect2 --print-prog-name=ld` 返回的是**裸名 `ld`**，
所以它走 `PATH` 查找。而 isolate 默认给子进程的环境**几乎是空的**，
`PATH` 根本不存在。

**修法**：

```bash
isolate --run -E PATH -- /usr/bin/g++ -O2 -std=c++17 main.cpp -o prog
```

**实测结果**：`OK (0.037 sec real)`，产物 17056 字节。

**这一条很重要**——它说明「在 isolate 里编译」不是要挂一堆目录，
而是要**给对 PATH**。一次配置，永久解决。

### 2.2 运行期只读：要先删默认规则

**反直觉的地方。** 第一次试的时候我以为「不给 `rw` 就是只读」，实测：

```
（1）不给任何 --dir        → write in box : ALLOWED
```

**因为默认规则就是 `box=./box:rw`**（`rules.c:347`）。

**正确写法**：

```bash
# 先删掉默认的 box 规则，再加一条不带 rw 的
isolate --run '--dir=box=' "--dir=box=$BOXDISK" -- ./prog
```

**实测**：

```
（2）--dir=box= + --dir=box=$B  → write in box : denied
                                  read model   : ok
```

**读完全正常，写被内核拒绝。** 这正是「只给读」的效果。

### 2.3 禁 fork/exec：`--processes=1` 就够了

同一个程序，在 `--processes=1` 下：

```
write in box   : ALLOWED        ← 当时还没加只读
fork           : denied
exec /bin/ls   : denied
```

**这个不是 `MSG_NOEXEC` 那种「抬高门槛」，是真的堵死。**

**所以用户要的「编译权限和运行权限分开」，在 isolate 里是这样：**

| 阶段 | 参数 | 能做的事 |
|---|---|---|
| **编译** | `--processes=128 --cg-mem=4G --dir=box=./box:rw` | fork g++ 的子进程、写产物 |
| **运行** | `--processes=1 --cg-mem=512M --dir=box= --dir=box=$B` | 读文件、算、stdin/stdout；**不能 fork、不能 exec、不能写** |

**两套参数，同一个盒子。**

### 2.4 两个盒子 + judge 中转

```
player answered: 'saw 0 1'
player answered: 'saw 1 2'
player answered: 'saw 2 3'
```

**每轮 4.24 ms（含 Python 启动摊薄）。**

**isolate 没有「把两个进程连起来」的原语，但不需要**——judge 本来就在中间。
这恰好是 Heurena 的形状。

### 2.5 64 MiB 文件

```
wrote 67108864 bytes
read model.bin : 67108864 bytes
```

**直接写进 box 目录就行**——box 是宿主上的真实目录（`/var/lib/isolate/<id>/box`），
不是 tmpfs。

**这对 `model.bin` 是个好消息**：不需要走 RPC 传二进制，
服务端把文件放到 box 目录里就完事。

---

## 三、所以架构可以怎么设计

**不要复用 unisolate 的形状**（`shim.py` 手工 setuid + mount + cgroup），
而是**把 isolate 当执行器**：

```
heurena-sandbox（普通用户进程）
    │
    ├─ 为每个评测分配两个 box id
    ├─ 把文件写进 box 目录（代码、model.bin）
    ├─ 编译阶段：isolate --run --processes=128 --cg-mem=4G --dir=box=...:rw
    ├─ 运行阶段：isolate --run --processes=1  --cg-mem=512M --dir=box= --dir=box=...
    │              stdin/stdout 直接继承 → judge 中转
    └─ 读 --meta 拿 facts
```

### 谁来当 judge 和 sandbox 之间的桥

**现在的形状**（`rpc_client.py`）：

```python
box.spawn(name="a", files={...}, command=[...], limits={...})
handle.write("move 7 7\n")
handle.read_line()
```

**换成 isolate 之后**，`spawn` 就是一次 `isolate --run` 的 `Popen`，
`write` / `read_line` 就是管道读写。**接口可以不变。**

**但 `files=` 这个参数变简单了**：不用把内容塞进信封，
**直接写到 box 目录**。64 MiB 的 `model.bin` 也就没有「信封上限」问题了。

### 一个重要的简化

现在为了让 64 MiB 进沙箱，我们要改：
- `MAX_FILES_BYTES` 64 → 192 MiB
- `rpc.py` 的二次方缓冲
- `validate.py` 接受二进制
- `unisolate/shim.py` 按类型写文件

**换成 isolate 之后，这些全都不需要**——文件是宿主目录里的普通文件，
沙箱只是 bind mount 它。

**这是这次重构最大的收益。**

---

## 四、代价

| 项 | 代价 |
|---|---|
| **setuid root** | 用户已接受；攻击面转移到 isolate 二进制 |
| **box id 管理** | 要分配和清理；`--cleanup` 必须可靠 |
| **`--meta` 的解析** | 要自己归类 timeout / oom / nonzero，不如现在的 `Facts` 干净 |
| **现有 7066 行** | `unisolate` 整层可以删，`heurena-sandbox` 的协议保留 |
| **两个 box = 两次 cgroup** | 现在的「一个评测一个 cgroup」要重新想内存预算 |

### 内存预算这条要重新设计

现在：一个评测 = 一个 cgroup，`totalMemoryMb` 是它的额度。

换成 isolate：`--cg-mem` 是 **per box**。两个玩家 = 两个 `--cg-mem`。
**「评测总预算」这个概念在 isolate 里没有对应物。**

**解法**：`totalMemoryMb` 拆成「每个玩家多少」，judge 自己去算。
这其实更简单，而且和用户刚定的「每人 512 MB」直接对上。

---

## 五、还没验的

| 项 | 状态 |
|---|---|
| `--meta` 在 timeout / oom / 被杀时写什么 | **未测** |
| box id 泄漏（进程崩了没 `--cleanup`）怎么办 | 未测 |
| 并发多个评测时的 box id 分配 | 未测 |
| 编译失败和运行失败怎么区分（现在的 `exit 2` 不变量） | 要重新设计 |
| WSL 里长时间跑稳不稳 | 未测 |
| `--processes=1` 对 Python 的影响（解释器要不要 fork） | 未测 |

**最后一条要注意**：Python 本身不起子进程，但 `import` 某些模块可能会。
`--processes=1` 下要验证 Python 程序能正常跑。

---

## 六、建议

**做。** 理由是这次 spike 验证了五条关键能力，而且它**顺带解决了
`model.bin` 那四个硬阻塞**：

| 原方案的硬阻塞 | isolate 之后 |
|---|---|
| 信封 64 MiB 装不下 128 MiB | **不存在**——文件在 box 目录里 |
| `rpc.py` 二次方缓冲 | **不存在**——不走 RPC 传文件 |
| `validate.py` 只接受 str | **不存在**——同上 |
| `shim.py` 文本模式写 | **不存在**——同上 |

**一个重构换掉四个阻塞，而且顺带拿到「编译/运行两套权限」。**

**下一步**：写一份架构设计（不是实现），把「谁是 judge、谁是 sandbox、
谁管 box id、内存怎么算」定下来，再动手。