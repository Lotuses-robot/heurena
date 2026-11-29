# 重构契约：`/work` 载荷与 judge 接口

> 2026-11-25。**这是并行实现的唯一依据。** 改它之前先改这份文档。
>
> 两份契约：
> 1. **Server → 驱动** 的 `/work` 载荷（跨仓库，最容易拼错的地方）
> 2. **驱动 → judge** 的 RPC 词汇（题包作者看到的全部东西）
>
> 背景：`docs/01-沙箱与执行层/最终架构-isolate.md`。

---

## 一、`/work` 载荷

### 1.1 形状

```json
{
  "evaluationId": "42",
  "key": "e-9f3a...",

  "judge": {
    "entry": "judge.py",
    "files": {"judge.py": "...", "renju.py": "..."}
  },

  "players": {
    "a": {"source": "…", "language": "cpp", "modelRef": "/srv/models/17.bin",
          "resources": ["renju.py"]},
    "b": {"source": "…", "language": "python", "modelRef": null,
          "resources": ["renju.py"]}
  },

  "limits": {
    "cpuMs": 10000,
    "wallMs": 60000,
    "playerMemMb": 512,
    "procLimit": 8
  },
  "judgeMemMb": 64,
  "evaluationWallMs": 125000,
  "maxPlayers": 2
}
```

> `evaluationWallMs` 必须是 `2 × wallMs + 5000`（§1.3 ④）——这里
> `2 × 60000 + 5000 = 125000`。`resources` 是 `meta.json` 里那些名字，
> 每个 side 各一份（§1.3 ③）。

### 1.2 每条的约束

| 字段 | 约束 | 谁校验 |
|---|---|---|
| `evaluationId` | 整数，和 `records.id` 一致 | 驱动回传时比对 |
| `key` | 现有规则不变 | 驱动 |
| `judge.entry` | **扁平文件名**（不含 `/`，且必须在 `judge.files` 里）| 驱动 |
| `judge.socket` | 驱动放在 **`judge/` 目录内**，judge 的工作目录就是它（§1.3 ⑤）| 驱动 |
| `judge.files` | 名字是单个路径分量；值是非空字符串；总大小 ≤ 4 MiB | 驱动（`validate.py`） |
| `players.<side>` | 键必须 ⊆ `{"a","b"}` 且非空 | 驱动 |
| `players.<side>.source` | 非空字符串；≤ 256 KiB | 驱动 |
| `players.<side>.language` | `python` / `cpp` / `c` | **驱动**（未知语言 → 拒绝整个评测） |
| `players.<side>.modelRef` | `null` 或驱动可读的**绝对路径** | 驱动；文件不存在 → 拒绝整个评测 |
| `players.<side>.resources` | 字符串数组，每项是 `meta.json` 的 `resources` 里的一个名字 | Server 产出；驱动把它们复制进该玩家的沙箱目录 |
| `limits.*` | 四个都必须，都为正整数 | 驱动（沿用「没有 unlimited」） |
| `judgeMemMb` | 正整数 | 驱动 |
| `evaluationWallMs` | > 2 × `limits.wallMs` | Server（`packs.evaluation_wall_ms` 保证，`checkpack` 复核） |
| `maxPlayers` | 1..2 | 驱动 |

### 1.3 三处刻意的不对称

**① 代码内联，模型走路径。** 代码最大 256 KiB，内联让驱动不依赖共享文件系统；
模型最大 64 MiB，走路径，**永不出现在 JSON 里**。

`modelRef` 是**同机绝对路径**。跨机部署时这个契约要改（加一个下载端点），
但 `docs/01-沙箱与执行层/最终架构-isolate.md` §七 已定「同机」，所以现在不做。

**「同机」不等于「同一个写法」。** Server 在 Windows 上、驱动在 WSL 里，
是同一台机器的两个世界：Server 写 `C:/Users/robot/heurena-data/models`，
驱动读 `/mnt/c/Users/robot/heurena-data/models`。载荷里必须是**驱动**的那个
写法——`os.path.isabs("C:/...")` 在 Linux 上是 False，发 Server 的写法会让
驱动拒绝整个评测。所以 Server 有 `--models-dir`（写到哪）和
`--driver-models-dir`（`modelRef` 怎么写）两个设置，**它们指向同一个目录**，
只是两套拼写。两边都在 Linux 时第二个留空即可。

**② `judge.files` 里没有玩家代码。** 现在的 `/work` 是
`{**pack_files, **player_files}` 混在一个字典里，**这就是 Z1**。
新形状下玩家代码只有一个入口 `players.<side>.source`，
**judge 不再通过文件名认识玩家**。

**③ `resources` 不单独传。** `meta.json` 的 `resources` 数组由 Server
**同时**放进 `judge.files` 和每个玩家的沙箱目录。题包作者不用再写
`PLAYER_RESOURCES` 样板（`出题指南.md` ② 那一整段可以删）。

在载荷里，这两处各有地方表达：

- 给 judge 的那份就是 `judge.files` 里同名的键（值照旧是文件内容）；
- 给玩家的那份是 `players.<side>.resources`，**只是一个名字数组**——
  内容由驱动从它手上的题包副本复制进该玩家的沙箱目录，不重复走 JSON。

**每个 side 各自一份，不是顶层一份。** 驱动拿到 `players.a.resources`
就知道该给 a 的目录放什么，不用回头去 `judge.files` 里找同名项。

**`heurena.json`（seed）也放在 `judge.files` 里。** 它由 Server 写在
judge 的工作目录，judge 读它决定谁执黑。它是 Server 产的文件、不是玩家的，
所以不进 `players`。题包不能有同名文件（`packs.RESERVED_NAMES`），所以不会撞。

**④ `evaluationWallMs` 是算出来的，不是题包声明的。**
`packs.evaluation_wall_ms(limits)` = `2 × limits.wallMs + 5000`
（`EVALUATION_WALL_MULTIPLE` × `wallMs` + `EVALUATION_REPORT_OVERHEAD_MS`）。

§1.1 的样例里 `wallMs: 60000` 配 `evaluationWallMs: 90000` **不满足 §1.2 的
`> 2 × wallMs`**（90000 < 120000）——样例和规则冲突，实现时以规则为准：
驱动要能拒掉自相矛盾的载荷，而 Server 这边永远产出满足不等式的值。
那 5000 ms 是 judge 报告的余量：两个玩家同时跑，外层钟至少要等于它们的最大值，
**严格大于**才留得下「发现死玩家、收事实、回话」的时间。

**⑤ judge 的 socket 必须放在 judge 自己的工作目录里。**
judge 在沙箱里跑，只挂载**它自己的目录**（`judge/`）。socket 放 `EV/` 下
judge 连不上——它看不见 `EV/`，只知道自己的工作目录。实测踩到。

**⑥ `judge.entry` 不是 `IDENT_RE`。**
`IDENT_RE` 不含点，而真实入口都叫 `judge.py`。规则是
「扁平文件名 + 必须在 `judge.files` 里」——防路径穿越，不防点。

**⑦ `run_in_box` 有一个可选的 `stderr` 参数。**
玩家的 stderr 得有条路出去。默认给管道；judge 的 box 用 `STDOUT` 合并。

### 1.4 驱动回传的结果

现有 `POST /api/sandbox/result` 的形状不变，只有一处新增：

```json
{"evaluationId": "42", "key": "...", "kind": "ok",
 "outcome": {...}, "usage": {"a": {...}, "b": {...}}}
```

`usage.<side>` 是 `--meta` 解析出来的 facts，字段名**沿用现在 judge 看到的**
（`status` / `exitCode` / `signal` / `cpuMs` / `wallMs` / `memPeakKb` / `reason` / `stderrTail`），
这样题包的 `_facts` 不用改。

**`memPeakKb` 的来源换成 `max-rss`**，不是 `cg-mem`——后者是 box 生命周期的，
编译和运行共用 box 时会偏大（`最终架构-isolate.md` §3.4）。

---

## 二、judge 接口

### 2.1 三个方法，没有别的

```python
from rpc_client import Sandbox, CompileFailed

box = Sandbox()

a = box.spawn("a")          # 驱动供给：源码、语言、资源、limits
b = box.spawn("b")

a.write("move 7 7\n")
line = a.read_line(4096)    # str | None
facts = a.wait()            # {"status": ..., "exitCode": ..., ...}
a.kill()

box.finish(outcome)
```

**`spawn` 不再收 `files` / `command` / `limits`。** 这三样全由驱动从
`/work` 载荷与 `meta.json` 决定。题包作者写不出来，也就写不错。

### 2.2 编译失败是异常，不是退出码

```python
from rpc_client import CompileFailed

try:
    a = box.spawn("a")
except CompileFailed as e:
    e.side       # "a"
    e.stderr     # 编译器的错误输出，已剥掉 box 路径
```

**如果题包不接这个异常**，驱动仍然把它记进 `finish` 的 outcome
（`result: "a_violation"`, `reason: "compile_failed"`），
**判负结果仍然正确**。接住它只是为了能自己定制文案。

这取代了 `COMPILE_FAILED_EXIT = 2` 这个约定——它依赖 `runner.py` 的 `execv`，
在两次 `--run` 下不存在了。

### 2.3 兼容性：**只支持新接口**

两个现有题包在同一个 PR 里改成新接口。
驱动的 `spawn` **遇到 `files`/`command` 参数直接拒绝**，而不是静默忽略——
一个忘了改的题包要立刻炸，不是跑了半局才怪。

### 2.4 不变的六个 op

`spawn` / `write` / `read_line` / `wait` / `kill` / `finish` 的**名字和语义**不变。
`read_line` 的 `max_bytes` 仍在，超长行仍然是 `protocol:unreadable` 违规。
所有 `Violation` 的 `kind` 取值不变。

> **2026-11-29 新增第 7 个：`close_stdin`。** 上面六个都没有变，这是纯增量。
>
> 它告诉玩家「输入完了」——一个读到 EOF 才输出的批处理程序（AHC 的典型形状）
> 原来永远等不到这个信号，只能撞墙钟。用法是
> `write` → `close_stdin` → `read_line`，**顺序不能换**：关闭之后再 `write`
> 会让玩家被判 `child_gone` 违规，而那是 judge 自己的错误。
>
> 加在执行层仓库（`heurena-execution`），`rpc_client.py` 和 `handlers.py`
> 各一处，那边的 209 个测试全绿。

---

## 三、`meta.json` 的改动

```json
{
  "title": "...", "kind": "versus", "statement": "...", "judge": "judge.py",
  "startsAt": "...", "endsAt": "...", "estimatedDurationMs": 40000,

  "limits": {
    "cpuMs": 10000, "wallMs": 60000,
    "playerMemMb": 512, "procLimit": 8
  },
  "judgeMemMb": 64,

  "resources": ["demo.py", "renju.py"],
  "tracks": [...]
}
```

| 变化 | 说明 |
|---|---|
| **删** `totalMemoryMb` | 由 `limits.playerMemMb` + `judgeMemMb` 取代（`最终架构-isolate.md` §3.3） |
| **删** `languageMemMb` | `playerMemMb` 已经是每人一个数，不再按语言覆盖 |
| **加** `limits` | 四个必填字段，和 `/work` 里的同名 |
| **加** `judgeMemMb` | 可选，缺省 64 |

> **2026-11-29 更新：`estimatedDurationMs` 已从题包格式删除（台账 X22）。**
> 下面的描述是当时的状态，保留作历史。现在墙钟完全由
> `packs.evaluation_wall_ms(limits)` 从 `limits.wallMs` 算出。

**`estimatedDurationMs` 还在，但不再决定任何时钟。** 它是「这场大概多久」的
展示 / 预估字段；墙钟由 `limits.wallMs` 经 §1.3 ④ 算出来。改之前它被
`checkpack`（`2 × estimatedDurationMs`）和 `dispatch`（`deadline_at`）各解释一次，
而 judge 又有一份 `LIMITS.wallMs` —— 三层时钟、只对了两层（`最终架构-isolate.md`
§4.3）。现在只有 `limits.wallMs` 一处。

**`playerMemMb` 的上下界是 64..4096。** 它是每人一个箱子的 `--cg-mem`，
也是 admission 预留的一半，所以 `packs` 在**加载时**拒绝越界值——
一个手滑的 `51200` 会预留 100 GB 把 gate 卡死，而 `8` 会让每个解释器起不来。

**judge.py 里不再有 `LIMITS` 常量。** 数值只在 `meta.json` 一处，
`checkpack` 检查它，驱动执行它。**一个数只有一个出处。**

### 为什么这样能「方便出题」

改之前，一个题包作者要写：

```python
LIMITS = {"cpuMs": 10_000, "wallMs": 60_000, "memMb": 256, "procLimit": 8}
PLAYER_RESOURCES = ("renju.py",)
resource_files = {n: open(...).read() for n in PLAYER_RESOURCES}
...
players = {side: _load_player(side) for side in ("a", "b")}   # 18 行
source, lang = players[side]
handles[side] = box.spawn(
    name=side, files={**lang.files(source), **resource_files},
    command=lang.command(), limits=lang.limits(LIMITS))
```

改之后：

```python
handles = {side: box.spawn(side) for side in ("a", "b")}
```

**五行变一行，`languages` / `renju` 的 import 全消失。**
（`renju.py` 仍会被送进玩家目录——靠 `meta.json` 的 `resources`。）

---

## 四、队 B 与队 C 的交界（三个纯函数）

**并行的前提。** B 写驱动逻辑、C 写怎么调 isolate，交界的签名先定死，
两边各自对着这份签名写测试，谁也不用等谁。

```python
# isolate_runner.py —— 队 C 拥有

class IsolateError(Exception):
    """isolate 自己出错（exit 2 / status XX）。不是玩家的错，重派。"""

def compile_in_box(
    *,
    box_id: int,
    ev_dir: str,          # 挂成 /box 的外部目录，产物落在这里
    language: str,        # "python" | "cpp" | "c"
    timeout_ms: int,
) -> None:
    """先 `--init` 再跑一次 `--run` 编译。成功返回；失败抛 CompileFailed。"""

def reset_box(*, box_id: int) -> None:
    """`--init`。清 cg-mem 和 cg-oom-killed，**清空 box 目录**，
    不动 ev_dir。两阶段之间必须调一次。"""

def run_in_box(
    *,
    box_id: int,
    ev_dir: str,
    argv: list[str],      # 在沙箱内执行，**必须是绝对路径**（isolate 不走 PATH）
    limits: dict,         # cpuMs / wallMs / playerMemMb / procLimit
    meta_path: str,       # 绝对路径，写完由 B 解析
    stdin,                # 文件对象，交给 subprocess
    stdout,               # 同上
    stderr=None,          # 可选；judge 的 box 传 STDOUT 合并
) -> subprocess.Popen:
    """先 `--init` 再跑一次 `--run`，返回 Popen。调用方负责 wait()、kill()、读 meta。"""

def cleanup_box(*, box_id: int) -> bool:
    """`--cleanup`，失败自动重试一次。返回是否成功。
    **必须幂等**，对不存在的 box 返回 True。"""
```

**四条不变量，C 保证、B 依赖：**

1. `compile_in_box` 失败时，`ev_dir` 里**没有产物**（B 会用「产物存在」做二次确认）。
2. `reset_box` 之后，`ev_dir` 里的文件**一个不少**（所以产物必须在 `ev_dir` 而不是 box 目录）。
3. `run_in_box` 返回的 `Popen` 一旦 `wait()` 返回，`meta_path` 就**已经写完**。
4. **每个阶段都先 `--init`**。`--run` 要求 box 已经 init 过，而
   「谁负责第一次 init」在契约里原来是空的——现在写死：`compile_in_box` 和
   `run_in_box` 各自开头 `--init` 一次。代价是每阶段多 0.85 ms，换来的是
   调用方永远不用想这件事。

**B 只依赖这三个函数和 `CleanupFailed`，不 import 任何 isolate 细节。**
C 只依赖 `ev_dir` 是一个可写的绝对路径，不 import 驱动的任何东西。

---

## 五、谁负责什么

| 契约条目 | 归属 | 验证方式 |
|---|---|---|
| `/work` 载荷的**产出** | 队 A · `dispatch/api.py` | 单测对 JSON 做形状断言（`tests/test_work_payload.py`） |
| `/work` 载荷的**消费** | 队 B · `validate.py` | 单测，逐字段的非法值 |
| `isolate_runner` 的四个函数 | 队 C | 单测 + 真 isolate |
| `modelRef` 落盘 | 队 A（写文件）+ B + C（读） | 端到端：真 judge 读出 64 MiB |
| `spawn` 语义 | 队 B · `handlers.py` | 端到端：真题包跑通 |
| `meta.json` 的 `limits` | 队 A · `packs.py` + `checkpack.py` | 单测：缺字段/越界 |
| 题包改写 | 队 D | `--check-pack` + 真对局 |

**跨仓库的只有前两行。** 两个人分别改这两处，必须对着**同一份 JSON 样例**写测试。样例在 §1.1。