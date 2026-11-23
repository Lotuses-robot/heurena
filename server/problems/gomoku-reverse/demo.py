#!/usr/bin/env python3
"""A demo player for reverse renju: legal moves, chosen at random.

It exists so every (problem, track) has someone in the pool from day one -- a
ladder with nobody on it is hard to tell apart from a broken one. It is not a
strategy sample: it does not look ahead, never checks whether its move makes
five (which loses here), and loses to anyone who tries.

That last point is worth being explicit about. In **this** variant a random
player is not merely weak; it will usually complete five by accident and lose
to its own move. The demo is here to fill the ladder, not to demonstrate the
game.

Read `statement.md` for the protocol and the reverse rules.
"""

import random
import sys

SIZE = 11


def read_line():
    line = sys.stdin.readline()
    if not line:
        raise SystemExit(0)
    return line.strip()


def main():
    header = read_line().split()
    # start <color> <seed>
    color = header[1] if len(header) > 1 else "black"
    seed = header[2] if len(header) > 2 else ""
    rng = random.Random(seed)

    board = [[None] * SIZE for _ in range(SIZE)]
    my_turn = color == "black"

    while True:
        parts = read_line().split()
        if not parts:
            continue
        if parts[0] == "end":
            return
        if parts[0] == "move":
            r, c = int(parts[1]), int(parts[2])
            if r >= 0:
                board[r][c] = "opponent"
            my_turn = True
        elif parts[0] == "pass":
            my_turn = True

        if not my_turn:
            continue

        empties = [(r, c) for r in range(SIZE) for c in range(SIZE)
                   if board[r][c] is None]
        if not empties:
            print("pass", flush=True)
            my_turn = False
            continue

        r, c = rng.choice(empties)
        board[r][c] = "me"
        print(f"move {r} {c}", flush=True)
        my_turn = False


if __name__ == "__main__":
    main()