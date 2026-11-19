#!/usr/bin/env python3
"""A minimal renju player: take the first empty square.

It plays legal moves and finishes a game, so it is a working starting point.
It does not defend, attack, or check for fouls -- a black player using this
will eventually lose on an overline or a double three, which is itself a
useful thing to see once.

Read `statement.md` for the protocol and the foul rules. `renju.py` ships in
the resources if you want to import the rule checks.
"""

import sys

SIZE = 15


def read_line():
    line = sys.stdin.readline()
    if not line:
        raise SystemExit(0)
    return line.strip()


def main():
    header = read_line().split()
    # start <color> <seed>
    color = header[1] if len(header) > 1 else "black"

    board = [[None] * SIZE for _ in range(SIZE)]
    my_turn = color == "black"

    def reply(r, c):
        print(f"move {r} {c}", flush=True)

    while True:
        parts = read_line().split()
        if not parts:
            continue
        if parts[0] == "end":
            # "end win" / "end lose" / "end draw". The judge kills the process
            # right after this line, so there is no time to do anything
            # expensive -- returning is enough.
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

        # First empty square, reading order. Slow to lose, fast to write.
        placed = False
        for r in range(SIZE):
            for c in range(SIZE):
                if board[r][c] is None:
                    board[r][c] = "me"
                    reply(r, c)
                    placed = True
                    my_turn = False
                    break
            if placed:
                break
        if not placed:
            print("pass", flush=True)
            my_turn = False


if __name__ == "__main__":
    main()