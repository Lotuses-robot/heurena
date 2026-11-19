#!/usr/bin/env python3
"""A gomoku judge: run two players against each other and report who won.

Runs outside the sandbox (S3: the judge is trusted), spawns the two players
inside it, and speaks the line protocol described in statement.md.

The seed comes from `heurena.json`, which the server writes into the working
directory. It decides who plays black: the platform does not know what a colour
is, so it can only promise that a redispatched game gets the same seed.

Everything the judge reports is in terms of `a` and `b`, the platform's labels
for the two submissions. Colour appears only inside this file.
"""

import json
import random
import sys

sys.path.insert(0, ".")

from rpc_client import Sandbox, Violation

SIZE = 15
WIN = 5
LIMITS = {"wallMs": 20000, "cpuMs": 15000, "memMb": 128, "procLimit": 8}

DIRECTIONS = ((0, 1), (1, 0), (1, 1), (1, -1))


def in_board(r, c):
    return 0 <= r < SIZE and 0 <= c < SIZE


def five_in_a_row(board, r, c, stone):
    for dr, dc in DIRECTIONS:
        count = 1
        for sign in (1, -1):
            step = 1
            while True:
                nr, nc = r + dr * step * sign, c + dc * step * sign
                if not in_board(nr, nc) or board[nr][nc] != stone:
                    break
                count += 1
                step += 1
        if count >= WIN:
            return True
    return False


def board_full(board):
    return all(board[r][c] is not None for r in range(SIZE) for c in range(SIZE))


class Forfeit(Exception):
    """A side did something this problem treats as a loss."""

    def __init__(self, side, reason):
        self.side = side
        self.reason = reason


def ask(handle, side, opponent_last):
    """Tell `side` the opponent's last move and read its answer.

    Returns (r, c), or None for a pass. Anything unreadable is a forfeit: a move
    that cannot be parsed is not a draw, it is a loss.
    """
    r, c = opponent_last
    handle.write(f"move {r} {c}\n")
    try:
        line = handle.read_line(max_bytes=64)
    except Violation as exc:
        raise Forfeit(side, exc.kind) from exc
    if line is None:
        raise Forfeit(side, "closed its output")
    parts = line.split()
    if parts == ["pass"]:
        return None
    if len(parts) != 3 or parts[0] != "move":
        raise Forfeit(side, f"sent {line!r}")
    try:
        return int(parts[1]), int(parts[2])
    except ValueError:
        raise Forfeit(side, f"sent {line!r}") from None


def play(handles, black, seed):
    """`handles` maps 'a'/'b' to spawned players; `black` is 'a' or 'b'.

    Splitting "which side" from "which colour" here means the rest of the
    function never has to remember the mapping -- and a result is always
    expressed in a/b terms.
    """
    white = "b" if black == "a" else "a"
    board = [[None] * SIZE for _ in range(SIZE)]
    handles[black].write(f"start black {seed}\n")
    handles[white].write(f"start white {seed}\n")

    last = {"a": (-1, -1), "b": (-1, -1)}
    current = black
    moves = 0

    while True:
        other = "b" if current == "a" else "a"
        try:
            answer = ask(handles[current], current, last[other])
        except Forfeit as exc:
            return {
                "result": "b_win" if exc.side == "a" else "a_win",
                "reason": f"{exc.side}: {exc.reason}",
                "moves": moves,
            }

        if answer is None:
            if not board_full(board):
                return {
                    "result": "b_win" if current == "a" else "a_win",
                    "reason": f"{current} passed on a non-full board",
                    "moves": moves,
                }
            return {"result": "draw", "reason": "board_full", "moves": moves}

        r, c = answer
        if not in_board(r, c) or board[r][c] is not None:
            # L22: an illegal move is a rule violation, not just a loss.
            # The verdict blames the side that just played (`current`) -- the
            # same mapping the win and forfeit branches use. Getting it
            # backwards freezes the innocent player and aborts their match
            # while the cheater carries on, so it is worth reading twice.
            return {
                "result": "a_violation" if current == "a" else "b_violation",
                "reason": f"{current} played {r},{c}",
                "moves": moves,
            }

        board[r][c] = current
        last[current] = (r, c)
        moves += 1
        if five_in_a_row(board, r, c, current):
            return {
                "result": "a_win" if current == "a" else "b_win",
                "reason": "five_in_a_row",
                "moves": moves,
            }
        if board_full(board):
            return {"result": "draw", "reason": "board_full", "moves": moves}
        current = other


def main():
    with open("heurena.json", encoding="utf-8") as f:
        seed = json.load(f)["seed"]

    # Same seed on every redispatch of this game, so the same side gets black
    # each time -- a game should not change its shape because it was retried.
    black = "a" if random.Random(seed).random() < 0.5 else "b"

    box = Sandbox()
    handles = {
        side: box.spawn(
            name=side,
            files={"main.py": open(f"player_{side}.py", encoding="utf-8").read()},
            command=["python3", "-u", "-I", "main.py"],
            limits=LIMITS,
        )
        for side in ("a", "b")
    }

    box.finish(play(handles, black, seed))


main()