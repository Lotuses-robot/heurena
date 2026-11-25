# 队 D 简报：题包改写

> 等队 B 的 `spawn` 接口定稿后派发。**派发前先读 `docs/01-沙箱与执行层/契约-work载荷与judge接口.md`
> 和队 B 的实现，确认下面每一处都对应得上。**

---

## 一、要改什么

### 1.1 `gomoku/judge.py`（688 行）

| 位置 | 现在 | 改成 |
|---|---|---|
| `:49-68` `_load_player` | 18 行，glob 找文件、读内容、`languages.for_name` | **整个删掉** |
| `:91` `LIMITS` | 常量 | **删掉**，数值移到 `meta.json` |
| `:170` `COMPILE_FAILED_EXIT = 2` | 编译失败的约定 | **删掉**，换成 `except CompileFailed` |
| `:547` 用 `exitCode == COMPILE_FAILED_EXIT` 判编译失败 | | 改成由驱动抛出、judge 接住 |
| `:618` `players = {side: _load_player(side) ...}` | | **删掉** |
| `:648-655` `resource_files` 读题包文件 | | **删掉**，`meta.json` 的 `resources` 由驱动负责 |
| `:664-668` `box.spawn(files=..., command=..., limits=...)` | 三个参数 | `box.spawn(side)` |

**`_refine` 里那段 `exitCode == COMPILE_FAILED_EXIT` 的判断要重写**——
新接口下编译失败是异常，不是退出码 2。但**保留判负行为**：
编译失败仍然 `_blame(outcome, loser, "compile_failed")`。

### 1.2 `gomoku-reverse/judge.py`（724 行）

同上，**外加删死代码**：`:70` 和 `:104` 各有一份 `SIZE`，`:91` 和 `:139` 各有一份 `LIMITS`，后者覆盖前者。删掉前一份。

### 1.3 两个 `meta.json`

```json
"limits": {"cpuMs": 10000, "wallMs": 60000, "playerMemMb": 512, "procLimit": 8},
"judgeMemMb": 64
```
- 删 `totalMemoryMb`、`languageMemMb`
- reverse 的数值是 `cpuMs: 5000, wallMs: 30000`（保持和现在 `LIMITS` 的第二个定义一致）

### 1.4 `docs/出题指南.md`

- spawn 那段「五行变一行」重写
- 删掉 `PLAYER_RESOURCES` 整段（`meta.json` 的 `resources` 接管了）
- 删掉 `-E -s` 那一大段（语言和命令由驱动决定，题包作者不用管了）
- **保留**「main() 裸调」那条——它和接口无关，仍然成立
- 加一节「编译失败怎么处理」：`try/except CompileFailed`

### 1.5 两个 `statement.md`

找到 numpy 那段警告，把「不要用 numpy，import 会崩」改成
**「BLAS 被强制单线程」**。依据 `docs/01-沙箱与执行层/最终架构-isolate.md` §6.2。

---

## 二、判据

1. `--check-pack` 对两个题包都通过
2. 真对局跑通，verdict 和 `docs/01-沙箱与执行层/基线-对拍verdict.md` 逐字一致
3. `grep -rn "languages\|COMPILE_FAILED_EXIT\|_load_player\|PLAYER_RESOURCES" problems/` **零命中**
4. 两个 judge 行数应该明显下降（预计各减 40–60 行）

---

## 三、如果队 B 的接口和契约不一致

**停下来问，不要猜。** 契约是并行的唯一依据；如果实现偏离了契约，
要么改实现、要么改契约，不能题包自己去适应一个没写下来的形状。