# 实现路线图：isolate 迁移 + model.bin

> 2026-11-25。**排期与验收文件**，不是设计。
> 设计见 `docs/01-沙箱与执行层/最终架构-isolate.md`；接口见 `docs/01-沙箱与执行层/契约-work载荷与judge接口.md`。
> 用户决定：本地分支 + PR 文档；judge 收源码；**含 model.bin**；只支持新接口。

---

## 零、基线（已测）

| 项 | 数字 |
|---|---|
| Server 单测 | **591 passed**（`PYTHONPATH=src .venv/bin/python -m unittest discover -s tests`，10.4 s） |
| 沙箱单测 | **149 passed**（17.1 s） |
| 主仓库未提交 | 49 modified + 138 untracked |
| 执行层未提交 | 2（`evaluation.py` modified，`languages.py` untracked） |

**未提交的 49 个改动是既有工作，不能丢。** 所以工作分支从**当前工作树状态**切出
（`git stash create` 的等价做法），不是从 `HEAD`。

---

## 一、并行分队

四个实现 agent + 一个验收 agent。**按文件所有权切，不按功能切**——两个人改同一个文件必然打架。

| 队 | 仓库 | 拥有的文件 |
|---|---|---|
| **A · Server 骨架** | Heurena | `core/packs.py`、`core/checkpack.py`、`dispatch/api.py`、`api/app.py`、`migrations/`、`versus/`（配额） |
| **B · 驱动核心** | heurena-execution | `config.py`、`validate.py`、`handlers.py`、`evaluation.py`、`supervisor.py`、`verdict.py`、`budget.py`、`watchdog.py` |
| **C · isolate 适配** | heurena-execution | **新增** `isolate_runner.py`、`boxpool.py`；`languages.py`；删 `unisolate/` |
| **D · 题包与文档** | Heurena | `problems/*/judge.py`、`problems/*/meta.json`、`出题指南.md`、两个题面的相关段落 |
| **E · 验收** | 两个 | 只读；写 `tests/e2e/` 与报告 |

**B 和 C 的边界**：B 写「驱动逻辑」，C 写「怎么调 isolate」。
交界是一个**纯函数接口**，B 定义、C 实现：

```python
# isolate_runner.py —— C 实现，B 调用
def compile_in_box(box: int, ev_dir: str, lang: str, timeout_ms: int) -> None: ...
def run_in_box(box: int, ev_dir: str, argv: list[str], limits: dict,
               meta_path: str, stdin, stdout) -> subprocess.Popen: ...
def reset_box(box: int) -> None: ...      # 两阶段之间的 --init
```

**这条接口写进 `docs/01-沙箱与执行层/契约-work载荷与judge接口.md` 之前，B 和 C 都不能开工。**
我把它补进去。

---

## 二、依赖顺序

```
阶段 0  Server 骨架（A）──┐
                            ├──> 阶段 2  题包改写（D）──> 阶段 4 验收（E）
阶段 1  驱动核心 + isolate（B,C）──┘
```

**阶段 0 和阶段 1 完全并行**，只共享契约。
**阶段 2 依赖两者**（题包要对着新接口写，也要能被新 Server 加载）。
**阶段 3 的 model.bin 在阶段 0 之后**，和阶段 2 并行。

### 阶段 0 · Server 骨架（A，可独立回滚）

| # | 任务 | 验收 |
|---|---|---|
| 0.1 | `meta.json` 加 `limits`/`judgeMemMb`，删 `totalMemoryMb`/`languageMemMb` | 单测：缺字段报错、越界报错 |
| 0.2 | `checkpack` 算术重写：`evaluationWallMs > 2 × wallMs`，`playerMemMb` 的上下界 | 单测 + 两个真题包 |
| 0.3 | `/work` 载荷改成契约 §1.1 | 单测对 JSON 做**逐字段**断言 |
| 0.4 | **Z1 修复**：玩家代码只有一个入口；`judge.files` 只装题包文件 | 单测：构造一个叫 `judge.py` 的提交，断言它进不了 `judge.files` |
| 0.5 | `resources` 同时进入 `judge.files` 和玩家目录 | 单测 |
| 0.6 | 迁移 `v11`：`models` 表 + `submissions.model_id`/`model_bytes` | 迁移测试（现有 `test_migrations.py` 的模式） |
| 0.7 | model.bin 上传/配额/清理 | 单测：配额不退、按提交计、清理判据 |

### 阶段 1 · 驱动核心 + isolate（B, C）

| # | 任务 | 队 | 验收 |
|---|---|---|---|
| 1.1 | `validate.py` 消费契约 §1.1，逐字段 | B | 单测：每条的非法值 |
| 1.2 | box 分配、`--cleanup` 先行、泄漏清扫 | C | 单测 + 真跑 100 次零泄漏 |
| 1.3 | `compile_in_box` / `run_in_box` / `reset_box` | C | 单测：三者的调用顺序 |
| 1.4 | `spawn` 收 `source`+`language`，内部编译→`--init`→运行 | B | 单测：假 `isolate` 记录 argv |
| 1.5 | `CompileFailed` 异常 + 不接也判负 | B | 单测两种路径 |
| 1.6 | `--meta` → facts（`memPeakKb` 取 `max-rss`） | B | 单测：六种 meta 形态 |
| 1.7 | judge 也进 box（`--cg-mem=judgeMemMb`） | B | 单测 + 端到端 |
| 1.8 | 删 `unisolate/` | C | 无 import 残留 |
| 1.9 | `heurena-sandbox` 不再要求 root | B | 单测：`_preflight` 不再 `_check_root` |

### 阶段 2 · 题包改写（D）

| # | 任务 | 验收 |
|---|---|---|
| 2.1 | `gomoku/judge.py` 用 `box.spawn(side)` | `--check-pack` 通过 |
| 2.2 | `gomoku-reverse/judge.py` 同 | 同上；**顺带删掉重复的 `SIZE`/`LIMITS`**（`:70`/`:104`） |
| 2.3 | 两个 `meta.json` 改成 `limits` | 加载通过 |
| 2.4 | `出题指南.md` 重写 spawn 那段 | 把「五行变一行」写进去 |
| 2.5 | 两个题面：删 numpy 警告，改成「BLAS 强制单线程」 | — |

### 阶段 3 · model.bin（A，与 2 并行）

| # | 任务 | 验收 |
|---|---|---|
| 3.1 | `PUT /mysubmission` 接受 `model.bin`（multipart） | 单测 |
| 3.2 | 配额：512 MiB/人/题，单次 ≤ 64 MiB，**不退** | 单测：重复上传也扣 |
| 3.3 | 清理：`is_active=0` 且无在途记录引用 | 单测（用 record #157 的形状） |
| 3.4 | `/work` 带 `modelRef` | 单测 |
| 3.5 | 前端（**只在用户明确要求时**） | — |

### 阶段 4 · 验收（E）

| # | 任务 | 对齐生产的含义 |
|---|---|---|
| 4.1 | 真 judge + 真题包 + 真 isolate 跑完整对局 | 和 `run_e2e.py` 同一标准：断言**verdict**，不只是「有结果」 |
| 4.2 | 两个语言 × 两个方向（py/cpp，黑白） | 4 局 |
| 4.3 | 64 MiB model.bin 走完整链路 | 从数据库到玩家进程 |
| 4.4 | 编译失败、运行崩溃、超时、OOM、违规 各一例 | 五种 kind |
| 4.5 | 泄漏：连跑 200 局，box 目录 / cgroup / 进程全空 | `ls /var/lib/isolate` 为空 |
| 4.6 | 并发：8 局同时 | 无互相干扰 |
| 4.7 | 和**旧执行层**的对拍：同一份代码同一 seed，verdict 一致 | 这是「对齐生产」最硬的一条 |

---

## 三、验收标准

**「测试要求对齐生产」我理解为四条，缺一条不算过：**

1. **真组件**：真 judge、真题包、真 isolate、真 cgroup。不用 mock 跑验收。
2. **断言 verdict**：不是「有 HTTP 响应」，是「judge 判对了谁赢、为什么」。
   `run_e2e.py` 的文件头已经立了这个标准。
3. **旧新对拍**：同一份提交、同一个 seed，旧执行层和新驱动的 verdict 必须一致。
   **不一致就是回归**，除非有文档化的理由。
4. **泄漏归零**：跑完 200 局，`/var/lib/isolate`、cgroup、残留进程全空。

---

## 四、交付物

```
docs/04-前端/PR-server.md            A 队的 PR 文档
docs/01-沙箱与执行层/PR-execution.md         B/C 队的 PR 文档
docs/01-沙箱与执行层/验收报告-isolate.md      E 队的测试结果
```

每个 PR 文档含：commit 列表、diff 统计、每个 commit 的一句话说明、
**测试命令与输出**、已知未做项。

**一条分支，不合并**——用户本地 review 后自己 merge。

---

## 五、风险

| 风险 | 缓解 |
|---|---|
| 基线不干净（49 个未提交改动） | 从工作树状态切分支，先 commit 一个快照 |
| B 和 C 的文件所有权重叠 | 交界是三个纯函数，写进契约 |
| 一次改三个东西，出问题难定位 | 阶段 0 和 1 并行但**分开的 commit**；阶段 4.7 对拍兜底 |
| model.bin 的清理判据 | 用 record #157 的真实形状写测试 |
| `--init` 清空 box 目录 | 产物放 bind mount 的外部目录（`最终架构-isolate.md` §一.1） |