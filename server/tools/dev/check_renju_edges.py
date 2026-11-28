"""Check the claims in the D1/D2 report against the actual renju.py.

Each case is built on a real board and the referee's own functions are asked.
The shapes are spelled out in the comments so a reader can check the
construction, not just the answer.

Run from the server directory:
    PYTHONPATH=src python tools/dev/check_renju_edges.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(SERVER, "problems", "gomoku"))

import renju  # noqa: E402

N = 15
B, W = renju.BLACK, renju.WHITE


def board():
    return renju.new_board(N)


def put(b, cells, stone=B):
    for r, c in cells:
        b[r][c] = stone


ROWS = []


def show(name, got, standard, note=""):
    mark = "same" if got == standard else "**DIFFERS**"
    print(f"  {name:<40} referee={str(got):<13} standard={str(standard):<13} {mark}")
    if note:
        print(f"  {'':<40} {note}")
    ROWS.append((name, got, standard))


def main() -> int:
    print("D1: is the board edge treated as an empty point?")
    print()

    # xxxx. with the edge on the left. Only (0,4) completes five, so this is a
    # closed four (冲四). An open four needs two completing points.
    b = board()
    put(b, [(0, 0), (0, 1), (0, 2), (0, 3)])
    show("edge four (0,0)-(0,3) is open?",
         renju._makes_open_four(b, 0, 3, 0, 1, B), False,
         "standard: one completing point -> closed four")

    # xxx.. with the edge on the left. Placing at (0,3) gives xxxx. which is
    # closed, so the three cannot become an open four -> closed three (眠三).
    b = board()
    put(b, [(0, 0), (0, 1), (0, 2)])
    show("edge three (0,0)-(0,2) is open?",
         renju._counts_as_open_three(b, 0, 2, 0, 1, B), False,
         "standard: only one way to extend -> closed three")

    # The corner the report names. Move at (0,0); xxx.. in both directions.
    # Horizontal  (0,0),(0,1),(0,2) then empty.
    # Vertical    (0,0),(1,0),(2,0) then empty.
    b = board()
    put(b, [(0, 1), (0, 2), (1, 0), (2, 0)])
    b[0][0] = B
    show("corner (0,0), xxx.. in two directions",
         renju.foul(b, 0, 0), None, "standard: neither three is open -> legal")

    # The left-edge case the report names: move at (7,0).
    # Horizontal  [edge] xxx..   -> closed three under standard
    # Vertical    .xxx.          -> a real open three
    b = board()
    put(b, [(7, 1), (7, 2), (6, 0), (8, 0)])
    b[7][0] = B
    show("left edge (7,0), one closed + one open three",
         renju.foul(b, 7, 0), None,
         "standard: only the vertical three counts -> legal")

    # Control: an interior .xxx. in two directions really is three-three.
    b = board()
    put(b, [(7, 5), (7, 6), (5, 7), (6, 7)])
    b[7][7] = B
    show("interior (7,7), .xxx. in two directions",
         renju.foul(b, 7, 7), "three_three", "control: must stay a foul")

    print()
    print("D2a: is a 'four' counted when its fifth point would make an overline?")
    print()

    # A four's defining property is "one more stone makes exactly five". The
    # shape below has exactly one empty point, and filling it joins the four to
    # the stone on its other side -- six in a row, which is an overline and an
    # illegal move for black. So there is no completing move, and no four.
    #
    # Everything outside the shape is an opponent stone, which is what makes
    # the fatal gap the *only* empty: without the blockers, some other point
    # completes five and the shape really is a four.
    line = "x.xxxx" + "o" * 9
    print(f"  line {line!r}  (o = opponent, so index 1 is the only empty)")
    show("move at 4, only gap makes six",
         renju._counts_as_four(line, 4), False,
         "standard: no single stone makes five, so it is not a four")

    # Control: the same four with an ordinary completing point really is a four.
    line_ok = ".xxxx" + "o" * 10
    show(f"control {line_ok!r} move at 4",
         renju._counts_as_four(line_ok, 4), True,
         "control: filling the gap makes exactly five")

    print()
    diffs = [row for row in ROWS if row[1] != row[2]]
    print(f"{len(diffs)} of {len(ROWS)} cases differ from the strict standard")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())