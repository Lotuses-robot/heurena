"""A gomoku player that plays the same square every turn, to force a violation.

`judge.py` turns an illegal move into `a_violation`/`b_violation`:

    if not in_board(r, c) or board[r][c] is not None:
        return {"result": "b_violation" if current == "a" else "a_violation", ...}

The first move on (0,0) is legal if the square is free. Every move after that
lands on an occupied square -- its own stone, or the opponent's -- so the game
ends in a violation within two turns of this file's first move.

Whichever colour `heurena.json`'s seed gives it, it violates. That is the point:
the seed decides black, and this file does not care.
"""

import sys

SQUARE = (0, 0)


def main():
    sys.stdin.readline()          # the "start <color> <seed>" line; unused

    while True:
        line = sys.stdin.readline()
        if not line:
            raise SystemExit(0)
        parts = line.split()
        if not parts or parts[0] not in ("move", "pass"):
            continue
        print(f"move {SQUARE[0]} {SQUARE[1]}", flush=True)


if __name__ == "__main__":
    main()