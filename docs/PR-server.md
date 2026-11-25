# PR · Server：`/work` 载荷、model.bin、题包迁移

> 分支 `refactor/isolate-eval`，基线 `master`（`a1d2de2`）。
> 配套 PR 在另一个仓库：`heurena-execution` 同名分支。
> **未合并，未 push。**

---

## 一、这个 PR 做了什么

三件事，按依赖顺序：

1. **`/work` 载荷重设计**——玩家代码只剩一个入口，顺带修掉 Z1。
2. **`model.bin`**——上传、配额、清理、派发引用。
3. **题包迁移到新接口**——两个 judge 各减 100 行上下。

---

## 二、逐 commit

| hash | 内容 |
|---|---|
| `622c115` | **对拍基线**：迁移前录的 14 行真 verdict。`unisolate` 删掉之后录不了了 |
| `2ecbe78` | 队 D 简报 |
| `e88662d` | `meta.json` 的 `limits` 取代 `totalMemoryMb` / `languageMemMb` |
| `f56b341` | `/work` 改成契约 §1.1；**Z1 修复** |
| `64587bc` | model.bin 上传、配额、清理、`modelRef` |
| `7565ed9` | 契约补 `resources`，修正 `evaluationWallMs` 的自相矛盾 |
| `98490f7` | 内存表一致性测试改成反向断言 |
| `104ef06` | model 落盘归组装点，`versus` 不 import `dispatch` |
| `7fe23e9` | 并行实现台账 |
| `e3734f3` | 契约五处缺口 + 语言表测试重写 |
| `221eb75` | **跨仓库接缝测试** |
| `b36c051` | 限额测试改从 `meta.json` 读 |
| `1d788aa` | 两个 judge 改成 `spawn(side)`（队 D） |
| `f8dd820` | 出题指南重写（队 D） |
| `f1cd278` | 两个 `rpc_client` 桩补 `CompileFailed` |
| `52651f9` | 旧接口测试按新契约重写 |

**41 个文件，+3794 / −1136。**

---

## 三、三个值得单独说的改动

### 3.1 Z1：玩家代码能覆盖 judge（安全）

**改动前**（`dispatch/api.py:176`）：

```python
files = {**pack_files, **player_files}    # 同名时玩家赢
```

今天不可利用，因为玩家只有一个固定文件名、题包禁止占用它——**保护是偶然的**。
`model.bin` 或 zip 之后玩家可以提交一个叫 `judge.py` 的文件，
**以 root 运行、在沙箱外、握着 RPC socket**。

**改动后**：`pack.judge_files()` 只从题包构建；玩家代码只有一个入口
`players.<side>.source`；不认识的玩家文件名**跳过**而不是接受。

由 `221eb75` 的跨仓库接缝测试验证——那是唯一同时读两边的测试。

### 3.2 `totalMemoryMb` 的两义性

它同时在干两件不相干的事：cgroup 天花板（要 1152）和 admission 预留
（实测 p95 只要 147），**差 7.8 倍**。第三道题就会「5 槽位 / 6 需求」永久降速。

拆成 `limits.playerMemMb` + `judgeMemMb`。`problems.total_memory_mb` 列保留但
语义改成 admission 预留（admission 还没实现，为改名加迁移不值得）。

### 3.3 `evaluationWallMs` 的样例是错的（我写错的）

契约 §1.1 原来写 `wallMs: 60000` 配 `evaluationWallMs: 90000`，
但 §1.2 要求 `> 2 × wallMs`。**照样例实现的消费方会放行一个必然饿死玩家的载荷。**
A 队发现并修正，同时写明这个值是**算出来的不是题包声明的**。

---

## 四、测试

```
Ran 687 tests in 15.9s
OK
```

命令：
```bash
MSYS_NO_PATHCONV=1 wsl -d Ubuntu-24.04 --user root -- bash -c \
  'cd /mnt/d/Fatalis/Projects/Heurena/server && \
   PYTHONPATH=src .venv/bin/python -m unittest discover -s tests'
```

基线是 591。新增 96，全部对着新契约。

`--check-pack` 两个题包都过：

```
gomoku         1/1 packs passed, 1 warning
gomoku-reverse 1/1 packs passed, 1 warning
```

两个 warn 是既有的（`statsTags` 没声明六个标签），不是这次引入的。

---

## 五、已知未做

| # | 项 | 原因 |
|---|---|---|
| 1 | **前端**（`web/`） | 用户手写的，明确只在要求时改。`model.bin` 的上传 UI 需要另外做 |
| 2 | **admission 实现** | `total_memory_mb` 语义已改好，但没有代码消费它 |
| 3 | `server/tools/baseline_verdicts.py` | 我写的桩，没实现。要么实现要么删 |
| 4 | `/srv/heurena/models` 目录 | 默认路径，部署时要建并设权限 |

---

## 六、部署注意

1. **跨仓库的配套改动必须一起上线。** 这个 PR 的题包依赖执行层的 `CompileFailed`
   和 `languages.py`。分开上会 `judge_crashed`——这件事发生过两次
   （`docs/事故-生产题包被开发覆盖.md`）。
2. **Server 要重启**才会重新读题包——它在启动时加载进内存。
3. **`server/problems/` 是运行时数据**，不是普通源码。以后改题包在 worktree 里做。