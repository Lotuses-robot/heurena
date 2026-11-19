#!/usr/bin/env python3
"""A minimal gomoku player: read the board, answer with the first empty cell."""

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
        line = read_line().split()
        if not line:
            continue
        if line[0] == "move":
            r, c = int(line[1]), int(line[2])
            if r >= 0:
                board[r][c] = "opponent"
            my_turn = True
        elif line[0] == "pass":
            my_turn = True
        if not my_turn:
            continue
        for r in range(SIZE):
            for c in range(SIZE):
                if board[r][c] is None:
                    board[r][c] = "me"
                    reply(r, c)
                    my_turn = False
                    break
            else:
                continue
            break
        else:
            print("pass", flush=True)
            my_turn = False


if __name__ == "__main__":
    main()
