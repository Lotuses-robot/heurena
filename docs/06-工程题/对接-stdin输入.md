# 对接：工程题的输入走 stdin

> 2026-11-29。**已完成**。台账 X51。
>
> 前置：`docs/06-工程题/契约-工程题接口.md` §十（题包字段）。

---

## 零、问题

AHC 的选手程序读 **标准输入**：

```
入力は以下の形式で標準入力から与えられる
```

Heurena 原来不是这样。玩家打开 `heurena.json` 读 seed：

```python
with open("heurena.json", encoding="utf-8") as f:
    n = int(json.load(f)["seed"])
```

**这个文件是平台发明的，AHC 没有。** 这不是设计选择，是被执行层限制逼出来的：

| | |
|---|---|
| 玩家的 stdin | 驱动给了 `stdin=subprocess.PIPE`（`handlers.py:318`） |
| judge 能往里写 | ✅ `player.write(text)` |
| judge 能说「写完了」 | ❌ **原来不能**。RPC 只有 6 个 op，没有 `close_stdin` |
| 后果 | 「读到 EOF 就输出」的程序永远等不到 EOF，撞墙钟 |

所以 judge 只能把 seed 写进文件让玩家读。

---

## 一、已完成：执行层加了第 7 个 op

`close_stdin`，`heurena-execution` 里的改动，209 测试全绿。

判题现在是：

```python
player.write(f"{n}\n")        # 输入
player.close_stdin()           # 输入完了
answer = player.read_line(4096)
```

**顺序不能换。** 关闭之后再 `write`，玩家会被判 `child_gone` 违规——
那是 judge 自己的错误，不是玩家的。

玩家的程序变成普通的 AHC 程序：

```python
import sys

def main():
    n = int(sys.stdin.readline())
    print(n * (n + 1) // 2)

if __name__ == "__main__":
    main()
```

**没有 `heurena.json`，没有 `open()`。**

---

## 二、要改什么

| # | 改什么 | 在哪 |
|---|---|---|
| 1 | 参考题的 judge 改成写 stdin | `problems/sum-engineering/judge.py` |
| 2 | 参考题的 demo 改成读 stdin | `problems/sum-engineering/demo.py` |
| 3 | 题面说明输入从 stdin 来 | `problems/sum-engineering/statement.md` |
| 4 | **`heurena.json` 不再给玩家** | `engineering/resolve.py` 去掉 `"resources": [SEED_FILE]` |
| 5 | 文档：题包格式里 `seeds` 的语义 | `契约-工程题接口.md` §十 |

**第 4 条要慎重。** 现在 `resolve.py` 把 `heurena.json` 加进玩家的 `resources`，是因为玩家读不到它。改成 stdin 之后，玩家的目录里**不该再有它**——留着就是两套输入方式并存，选手会困惑。

但 `heurena.json` **仍然要给 judge**：`dispatch/api.py` 的 `judge_files["heurena.json"] = {"seed": ...}` 保留。judge 需要知道这一例的 seed 是什么，才能算出期望答案。

**所以分工是**：
- judge 拿到 `heurena.json`（平台注入，读 seed）
- 玩家从 stdin 拿到输入（judge 决定怎么格式化）

---

## 三、谁决定 stdin 上写什么

**judge，不是平台。**

平台只保证「这一例的 seed 是 X」。至于 X 怎么变成输入、输入长什么样，是题包的事：

```python
# judge 自己决定
gen = open("gen.py").read()          # 或者直接算
player.write(the_input_this_problem_needs)
player.close_stdin()
```

这和对战题一致：judge 决定怎么和玩家交互，平台不插手。

**对 AHC 式题目**，judge 大概会：
1. 读 seed
2. 用种子生成输入（或者题包自带 `gen.py`）
3. 写进 stdin
4. 关闭
5. 读答案，算分

---

## 四、兼容性

**旧题包不会坏。** 现在的 `sum-engineering` 用文件，改成 stdin 是题包自己的事。平台不强制。

两种方式并存是可以的：
- 用文件的题包：玩家自己 `open()`（需要把文件名放进 `resources`）
- 用 stdin 的题包：judge `write` + `close_stdin`

**但参考题应该示范 stdin**，因为那是 AHC 的形状，新作者会照抄。

---

## 五、顺序

```
执行层加 close_stdin op  →  有测试证明可用
         ↓
Heurena 改参考题（judge + demo + statement）
         ↓
真沙箱验证：参考解仍然满分
         ↓
文档更新
```

**每步都要真沙箱验。** 上一轮的教训：`heurena.json` 拿不到这件事，单测全绿，真跑 0 分。

---

## 六、还没定的

| # | 问题 | 影响 |
|---|---|---|
| 1 | `close_stdin` 之后玩家还能不能 `read_line`？ | 能——stdout 是另一个管道。要在测试里确认 |
| 2 | 一个 judge 能不能对同一个玩家 spawn→write→close→再 spawn？ | **不能**。`spawn` 拒绝重名，`kill` 不释放 side。这仍然限制「一次 spawn 跑多例」 |
| 3 | `close_stdin` 对还没 spawn 的 side | `_handle` 返回 `bad_request`，和 `write` 一致 |

第 2 条是既有约束（调研文档 §Q4 记过），不是这次引入的。
