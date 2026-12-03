#!/usr/bin/env python3
"""ohjing 判题程序：跑一个实例，返回这一例的分数。

**这是一道工程题（kind = "engineering"），不是对战题。** 跑一个人的程序，
拿到一串动作，按官方规则算出一个非负整数分，交给平台。

和五子棋那种对战题的区别，只有三处：

  1. 只起**一个**玩家（side `"a"`），没有对手。
  2. 结果是 `{"score": ..., "reason": ..., "tags": [...]}`，
     不是 `a_win` / `b_win` 那五个值。
  3. 选手输出非法**不算违规、不冻结**——这一例记 0 分，别的实例照常跑。
     官方规则就是这么定的（台账 X15）。

---

## 跑法

判题机把这一局的工作目录准备好，里面有：

    judge.py         这个文件
    ohjing.py        生成器 + 评分器（纯逻辑，无依赖）
    chacha.py        随机数移植，生成器要用
    heurena.json     {"seed": "..."} 这一例的种子
    a.<后缀>         选手的代码（后缀是语言：.py / .cpp / .c）

judge 通过 `judge.py` 旁边那个 `rpc_client` 和沙箱说话。沙箱会自己把选手
代码写进沙箱目录并编译，judge 只负责：起进程 → 喂输入 → 收输出 → 算分。

---

## 为什么输出格式放宽到「整个 stdout」

选手在 2 秒里可能要输出上万条动作。如果规定「一行一个动作」，光刷新和
换行就吃掉不少时间；而官方题面本来就是「一行一个字符，或者一行一串都行」。
所以这里读的是**全部标准输出**，不是按行读，避免把选手的换行习惯变成
一个隐藏的失分点。
"""

import json
import os
import sys

sys.path.insert(0, ".")

import ohjing
from rpc_client import Sandbox, Violation, CompileFailed


# 选手的时间、内存、进程数上限**不在这里**，在 `meta.json` 的 `limits` 里。
# 沙箱从那里读，judge 既读不到也改不了——写一份副本只会让人以为改这里有效。


def _read_seed():
    """这一例的种子。

    工程题的种子是**题包写死的**（`meta.json` 的 `seeds`），不是每局随机。
    同一份提交必须跑同一批种子，分数才可比（台账 X14）。
    """
    with open("heurena.json", encoding="utf-8") as f:
        return json.load(f)["seed"]


def _render_input(cells):
    """把地图排成官方输入格式：第一行 N，之后 N 行、每行 N 个数。"""
    lines = [str(ohjing.N)]
    for i in range(ohjing.N):
        row = cells[i * ohjing.N:(i + 1) * ohjing.N]
        lines.append(" ".join(str(v) for v in row))
    return "\n".join(lines) + "\n"


def _collect_output(handle):
    """读完选手的全部输出。

    读法是一行一行读到 EOF。`read_line` 在进程关掉 stdout 之后返回 `None`；
    如果选手输出了一行超过上限的，沙箱会抛 `Violation`——那是**协议层**的
    问题，不是「动作非法」，所以这里让它往下传，由 `main()` 统一记 0 分。
    """
    chunks = []
    while True:
        line = handle.read_line(1 << 20)    # 1 MiB 一行，足够
        if line is None:
            break
        chunks.append(line)
    return "".join(chunks)


def _score_from_output(cells, text):
    """算分，同时给出人能读的原因。

    返回 `(分数, reason, 说明)`。
    """
    moves, error = ohjing.validate_output(cells, text)

    if error is not None:
        # 动作非法：官方规则是整次输出 0 分，不是违规。
        return 0, "illegal_move", error

    if not moves:
        # 一个动作都没有。合法，但显然 0 分。
        return 0, "no_output", "没有输出任何动作"

    total, move_count = ohjing.score(cells, moves)

    # `score()` 只说返回了分数，没说清没清完。用「满分公式成不成立」判断：
    # 全清完时 分数 = 400 + 16000 - 移动次数；没清完时 分数 = 400 - 剩余数，
    # 后者与移动次数无关，所以两者不会撞车。
    finished_value = ohjing.N * ohjing.N + 2 * ohjing.N * ohjing.N * ohjing.N
    if total == finished_value - move_count:
        return total, "all_cleared", f"{move_count} 次移动，全部消完"
    return total, "incomplete", f"还有牌没消掉，得到 {total} 分"


def main():
    seed = _read_seed()
    cells = ohjing.gen(seed)
    stdin_text = _render_input(cells)

    box = Sandbox()
    try:
        try:
            player = box.spawn("a")
        except CompileFailed as exc:
            # 编译失败 = 每一例都 0 分（台账 X15）。不冻结，不重试。
            box.finish({
                "score": 0,
                "reason": "compile_failed",
                "tags": ["compile_failed"],
                "data": {"compileError": (exc.stderr or "")[:4096]},
            })
            return

        player.write(stdin_text)
        player.close_stdin()

        text = _collect_output(player)
        # `wait()` 的返回值里有退出码、信号、CPU/内存用量。这一道题不用它
        # 做判定——**判分只看输出**——但把状态记进 `data`，出问题时能查。
        facts = player.wait()

        total, reason, detail = _score_from_output(cells, text)

        box.finish({
            "score": total,
            "reason": reason,
            "tags": [reason],
            "data": {
                "detail": detail,
                "status": facts.get("status"),
                "exitCode": facts.get("exitCode"),
                "cpuMs": facts.get("cpuMs"),
                "wallMs": facts.get("wallMs"),
            },
        })
    except Violation as exc:
        # 选手的程序破坏了行协议：一行太长、输出了非法 UTF-8、或者中途死了
        # 但还有半行没读完。这**不是**「动作非法」。按台账 X15，工程题
        # 不因此冻结提交——这一例 0 分。
        box.finish({
            "score": 0,
            "reason": "protocol_violation",
            "tags": ["protocol_violation"],
            "data": {"detail": f"{exc.kind}: {exc.message}"},
        })


main()
