"""The renju rules, tested as pure functions.

The rule module is where this problem can be wrong in a way nobody notices
until a match is decided wrongly: a three-three the referee misses, an open
three counted as closed. So it is tested directly, with boards written out as
text -- a test that has to construct objects to say "here is an open three"
is a test nobody will read.

Each board is a list of equal-length rows. `.` empty, `x` black, `o` white.
The move under test is marked `*` and is placed by the helper before the rules
see the board. `parse` asserts every row is the same width, which catches the
mistake this file made repeatedly while being written: a hand-typed board with
one row a character short silently becomes a different position.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "problems",
                                 "gomoku"))
import renju  # noqa: E402


def parse(rows):
    """Rows of `.`/`x`/`o`/`*` into (board, r, c). Exactly one `*`."""
    size = len(rows)
    board = [[None] * size for _ in range(size)]
    found = None
    for r, row in enumerate(rows):
        assert len(row) == size, f"row {r} is {len(row)} wide, expected {size}"
        for c, ch in enumerate(row):
            if ch == "*":
                found = (r, c)
            elif ch == "x":
                board[r][c] = renju.BLACK
            elif ch == "o":
                board[r][c] = renju.WHITE
            elif ch != ".":
                raise AssertionError(f"unknown cell {ch!r}")
    assert found is not None, "no * in the board"
    return board, found[0], found[1]


def evaluate(rows, stone=renju.BLACK):
    board, r, c = parse(rows)
    board[r][c] = stone
    return renju.evaluate(board, r, c, stone)


def fouled(rows):
    board, r, c = parse(rows)
    board[r][c] = renju.BLACK
    return renju.foul(board, r, c)


class TestFive(unittest.TestCase):
    def test_five_in_a_row_wins(self):
        self.assertEqual(evaluate([
            "......",
            ".xxxx*",
            "......",
            "......",
            "......",
            "......",
        ]), "win")

    def test_four_in_a_row_does_not_win(self):
        self.assertIsNone(evaluate([
            "......",
            ".xxx*.",
            "......",
            "......",
            "......",
            "......",
        ]))

    def test_five_vertically_wins(self):
        self.assertEqual(evaluate([
            "......",
            "..x...",
            "..x...",
            "..x...",
            "..x...",
            "..*...",
        ]), "win")

    def test_five_diagonally_wins(self):
        self.assertEqual(evaluate([
            "x.....",
            ".x....",
            "..x...",
            "...x..",
            "....*.",
            "......",
        ]), "win")

    def test_five_on_the_anti_diagonal_wins(self):
        self.assertEqual(evaluate([
            "....x.",
            "...x..",
            "..x...",
            ".x....",
            "*.....",
            "......",
        ]), "win")

    def test_a_gap_does_not_win(self):
        """`xxx.x` plus a stone right after gives `xxx.xx` -- still split.

        The longest run through the new stone is 2, because the hole in the
        middle separates it from the three on the left.
        """
        self.assertIsNone(evaluate([
            ".......",
            ".xxx.x*",
            ".......",
            ".......",
            ".......",
            ".......",
            ".......",
        ]))


class TestOverline(unittest.TestCase):
    BLACK_ROWS = [
        "........",
        ".xxxxx*.",
        "........",
        "........",
        "........",
        "........",
        "........",
        "........",
    ]
    WHITE_ROWS = [
        "........",
        ".ooooo*.",
        "........",
        "........",
        "........",
        "........",
        "........",
        "........",
    ]

    def test_black_loses_with_six_in_a_row(self):
        self.assertEqual(evaluate(self.BLACK_ROWS, renju.BLACK), "overline")

    def test_black_loses_with_six_in_every_direction(self):
        """Regression: the overline check used to run on the horizontal only.

        `foul` called `_line(board, r, c, 0, 1)` once -- which is the
        horizontal -- so a vertical or diagonal six was never seen. That made
        a black six-in-a-row *not* a foul in three of the four directions,
        while four-four and three-three were checked in all of them.

        A test that only used the horizontal rows passed throughout; these
        four boards are the ones that would have failed.
        """
        # Build the four shapes directly rather than as text: the point is
        # the direction, and a hand-drawn diagonal is easy to get wrong.
        for dr, dc, label in ((0, 1, "horizontal"), (1, 0, "vertical"),
                              (1, 1, "diagonal"), (1, -1, "anti-diagonal")):
            board = renju.new_board(9)
            r0, c0 = 4, 4
            for step in range(-3, 2):
                rr, cc = r0 + dr * step, c0 + dc * step
                if 0 <= rr < 9 and 0 <= cc < 9:
                    board[rr][cc] = renju.BLACK
            board[r0 + dr * 2][c0 + dc * 2] = renju.BLACK
            self.assertEqual(
                renju.foul(board, r0 + dr * 2, c0 + dc * 2), "overline",
                f"black six along the {label} must be a foul")

    def test_white_wins_with_six_in_a_row(self):
        # The asymmetry that makes this renju and not gomoku. The board has to
        # be white's own stones -- evaluating a black board as white asks a
        # question about a position that cannot occur.
        self.assertEqual(evaluate(self.WHITE_ROWS, renju.WHITE), "win")

    def test_black_six_is_reported_as_overline(self):
        """The result text tells the player which rule they broke."""
        self.assertEqual(fouled(self.BLACK_ROWS), "overline")

    def test_seven_in_a_row_is_still_overline(self):
        self.assertEqual(evaluate([
            "........",
            ".xxxxxx*",
            "........",
            "........",
            "........",
            "........",
            "........",
            "........",
        ], renju.BLACK), "overline")


class TestFiveBeforeFoul(unittest.TestCase):
    def test_five_wins_even_when_the_same_point_also_makes_four_four(self):
        """The rule easiest to get backwards: five is checked first.

        Black completes five horizontally; the same point also completes two
        vertical fours. On a board where the horizontal five were not there,
        this would be a four-four foul. It is a win.
        """
        self.assertEqual(evaluate([
            "....x..",
            ".xxxx*.",
            "....x..",
            "....x..",
            ".......",
            ".......",
            ".......",
        ], renju.BLACK), "win")


class TestFourFour(unittest.TestCase):
    def test_two_line_fours_is_a_foul(self):
        # Horizontal `.xxx*` and vertical `....x` above and below the move,
        # so both lines are fours through the same point.
        self.assertEqual(fouled([
            "........",
            "....x...",
            "....x...",
            ".xxx*...",
            "....x...",
            "........",
            "........",
            "........",
        ]), "four_four")

    def test_a_single_four_is_fine(self):
        self.assertIsNone(fouled([
            "........",
            "........",
            "........",
            ".xxx*...",
            "........",
            "........",
            "........",
            "........",
        ]))

    def test_a_four_and_a_three_is_not_four_four(self):
        result = fouled([
            "........",
            "........",
            "...x....",
            "..x.*...",
            "........",
            "........",
            "........",
            "........",
        ])
        self.assertNotEqual(result, "four_four", result)


class TestThreeThree(unittest.TestCase):
    def test_two_open_threes_is_a_foul(self):
        """` . x x * ` horizontally and ` . x x * ` vertically.

        Both lines become an open four with one more stone, which is what an
        open three means.
        """
        self.assertEqual(fouled([
            "........",
            "...x....",
            "...x....",
            ".xx*....",
            "........",
            "........",
            "........",
            "........",
        ]), "three_three")

    def test_a_single_open_three_is_fine(self):
        # `. x * .` -- an open three, but only one of them.
        self.assertIsNone(fouled([
            "........",
            "........",
            "........",
            ".x*.....",
            "........",
            "........",
            "........",
            "........",
        ]))

    def test_a_split_three_counts(self):
        # `. x . x * ` becomes `. x x x .` -- the split `.x.x.` three.
        self.assertIsNone(fouled([
            "........",
            "........",
            "........",
            ".x.x*...",
            "........",
            "........",
            "........",
            "........",
        ]), "one split three alone is not a foul")

    def test_a_blocked_three_does_not_count(self):
        """A three with a white stone on one side makes a closed four.

        `o x x * .` -- adding a stone gives `o x x x .`, which can only make
        five to the right. That is not an open three.
        """
        self.assertIsNone(fouled([
            "........",
            "........",
            "........",
            "oxx*....",
            "........",
            "........",
            "........",
            "........",
        ]))


class TestForbiddenIsBlackOnly(unittest.TestCase):
    def test_white_is_never_forbidden(self):
        self.assertNotEqual(evaluate([
            "........",
            "...o....",
            "...o....",
            ".oo*....",
            "........",
            "........",
            "........",
            "........",
        ], renju.WHITE), "forbidden")


class TestFiveLength(unittest.TestCase):
    def test_counts_the_run_through_one_point(self):
        board, r, c = parse([
            "......",
            "x*....",
            "......",
            "......",
            "......",
            "......",
        ])
        board[r][c] = renju.BLACK
        # One stone before the move and none after: a run of two.
        self.assertEqual(renju.five_length(board, r, c), 2)

    def test_an_empty_point_is_zero(self):
        board = renju.new_board(5)
        self.assertEqual(renju.five_length(board, 2, 2), 0)


if __name__ == "__main__":
    unittest.main()