"""The reverse-renju rules, tested as pure functions.

Two things define this variant and both can be wrong silently: five must lose
rather than win, and both colours must be bound by the foul shapes. A referee
that got either backwards would still produce plausible-looking games.

Boards are written as text -- `.` empty, `x` black, `o` white, `*` the move
under test, placed by `parse` before the rules see the board. Same convention
as `test_renju.py`, so the two files read alike.

This module loads the **reverse pack's** `renju.py`, not the ordinary one.
`judge_loader.load_judge` clears `sys.modules["renju"]` and puts the requested
pack first on `sys.path`, so the two rule modules can be tested in one process
without one shadowing the other.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import judge_loader  # noqa: E402

# Loading the judge is what puts the reverse pack's directory first on
# `sys.path`; the `renju` it imports is the reverse one.
judge = judge_loader.load_judge(pack="gomoku-reverse",
                                name="reverse_renju_rules")
import renju  # noqa: E402

PACK = judge_loader.pack_dir("gomoku-reverse")

EMPTY, BLACK_STONE, WHITE_STONE, MOVE = ".", "x", "o", "*"


def parse(rows):
    """Rows of text to (board, r, c), with the `*` move left off the board.

    Asserts every row is the same width: a hand-typed board one character
    short is a different position, and that mistake is invisible until a test
    fails for the wrong reason.

    **The stone is not inferred from the board.** Which colour the `*` is
    belongs to the caller (`evaluate(rows, stone=...)`), because a board can
    contain both colours and the answer is what the test is asking about.
    Inferring it from a neighbour was the bug this file started with.
    """
    width = len(rows[0])
    assert all(len(row) == width for row in rows), "ragged board"
    board = [[None] * width for _ in rows]
    move = None
    for r, row in enumerate(rows):
        for c, ch in enumerate(row):
            if ch == MOVE:
                assert move is None, "more than one * on the board"
                move = (r, c)
            elif ch == BLACK_STONE:
                board[r][c] = renju.BLACK
            elif ch == WHITE_STONE:
                board[r][c] = renju.WHITE
            else:
                assert ch == EMPTY, f"unexpected character {ch!r}"
    assert move is not None, "no * on the board"
    return board, move[0], move[1]


def evaluate(rows, stone=renju.BLACK):
    board, r, c = parse(rows)
    # The rule functions assume the move is already on the board -- `foul`
    # says so in its docstring, and `five_length` counts the stone at (r, c)
    # because it is there. Placing it here is what makes the text boards mean
    # what they look like.
    board[r][c] = stone
    return renju.evaluate(board, r, c, stone)


def fouled(rows, stone=renju.BLACK):
    board, r, c = parse(rows)
    board[r][c] = stone
    return renju.foul(board, r, c, stone)


class TestFiveLoses(unittest.TestCase):
    """The one rule that defines the variant."""

    def test_five_in_a_row_loses(self):
        self.assertEqual(evaluate([".....",
                                   ".....",
                                   "xx*xx",
                                   ".....",
                                   "....."]), "lose_five")

    def test_five_vertically_loses(self):
        self.assertEqual(evaluate(["..x..",
                                   "..x..",
                                   "..*..",
                                   "..x..",
                                   "..x.."]), "lose_five")

    def test_five_diagonally_loses(self):
        self.assertEqual(evaluate(["x....",
                                   ".x...",
                                   "..*..",
                                   "...x.",
                                   "....x"]), "lose_five")

    def test_five_on_the_anti_diagonal_loses(self):
        self.assertEqual(evaluate(["....x",
                                   "...x.",
                                   "..*..",
                                   ".x...",
                                   "x...."]), "lose_five")

    def test_white_five_loses_too(self):
        self.assertEqual(evaluate([".....",
                                   ".....",
                                   "oo*oo",
                                   ".....",
                                   "....."],
                                  stone=renju.WHITE), "lose_five")

    def test_six_in_every_direction_loses(self):
        """Regression: the overline check used to be horizontal-only.

        Six is `lose_overline` in this variant, and the check that finds it
        called `_line(..., 0, 1)` -- the horizontal -- once. Vertical and
        diagonal sixes went unpunished, in both packs.
        """
        for dr, dc, label in ((0, 1, "horizontal"), (1, 0, "vertical"),
                              (1, 1, "diagonal"), (1, -1, "anti-diagonal")):
            board = renju.new_board(11)
            r0, c0 = 5, 5
            for step in range(-3, 2):
                rr, cc = r0 + dr * step, c0 + dc * step
                board[rr][cc] = renju.BLACK
            board[r0 + dr * 2][c0 + dc * 2] = renju.BLACK
            move = (r0 + dr * 2, c0 + dc * 2)
            self.assertEqual(renju.evaluate(board, *move, renju.BLACK),
                             "lose_overline",
                             f"black six along the {label} must lose")

    def test_four_does_not_lose(self):
        self.assertIsNone(evaluate([".....",
                                    ".....",
                                    "xx*x.",
                                    ".....",
                                    "....."]))

    def test_a_gap_is_not_five(self):
        self.assertIsNone(evaluate([".....",
                                    ".....",
                                    "xx.x*",
                                    ".....",
                                    "....."]))

    def test_six_in_a_row_loses_as_overline(self):
        self.assertEqual(evaluate(["......",
                                   "......",
                                   "xx*xxx",
                                   "......",
                                   "......"]),
                         "lose_overline")


class TestFoulsBindBothColours(unittest.TestCase):
    """Standard renju binds black; this variant binds both.

    The boards are the ordinary pack's validated foul shapes (see
    `test_renju.py`), recoloured. Reusing them is the point: if a shape is a
    foul for black there, it must be a foul for white here, or the variant's
    one real rule difference is not implemented.
    """

    def test_white_double_four_loses(self):
        self.assertEqual(evaluate([
            "........",
            "....o...",
            "....o...",
            ".ooo*...",
            "....o...",
            "........",
            "........",
            "........",
        ], stone=renju.WHITE), "lose_foul")

    def test_black_double_four_loses(self):
        self.assertEqual(evaluate([
            "........",
            "....x...",
            "....x...",
            ".xxx*...",
            "....x...",
            "........",
            "........",
            "........",
        ]), "lose_foul")

    def test_white_double_three_loses(self):
        self.assertEqual(evaluate([
            "........",
            "...o....",
            "...o....",
            ".oo*....",
            "........",
            "........",
            "........",
            "........",
        ], stone=renju.WHITE), "lose_foul")

    def test_black_double_three_loses(self):
        self.assertEqual(evaluate([
            "........",
            "...x....",
            "...x....",
            ".xx*....",
            "........",
            "........",
            "........",
            "........",
        ]), "lose_foul")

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

    def test_a_single_open_three_is_fine(self):
        self.assertIsNone(fouled([
            "........",
            "........",
            "........",
            "..x*....",
            "........",
            "........",
            "........",
            "........",
        ]))


class TestFiveIsCheckedBeforeFouls(unittest.TestCase):
    """A move that makes five is decided by that, not by other shapes."""

    def test_five_wins_over_a_simultaneous_foul(self):
        # Horizontal five through the move, plus a vertical line that would
        # be a four. Under misere the mover loses either way; the recorded
        # reason must say five.
        board = renju.new_board(11)
        for c in (3, 4, 6, 7):
            board[5][c] = renju.BLACK
        for r in (1, 2, 3, 4):
            board[r][6] = renju.BLACK
        board[5][5] = renju.BLACK          # the move itself
        verdict = renju.evaluate(board, 5, 5, renju.BLACK)
        self.assertEqual(verdict, "lose_five",
                         "five must be decided as five, not as a foul")


class TestBoardSize(unittest.TestCase):
    def test_the_pack_judges_on_eleven(self):
        """The variant is 11x11, not 15x15 (L55)."""
        self.assertEqual(judge.SIZE, 11)

    def test_new_board_follows_the_size_argument(self):
        self.assertEqual(len(renju.new_board(11)), 11)
        self.assertEqual(len(renju.new_board(11)[0]), 11)


class TestResourceLimits(unittest.TestCase):
    """The pack's numbers, from `meta.json` -- the only place they live now.

    These used to read the judge's own `LIMITS` constant. Contract §三 removed
    it: one number, one home, checked by `checkpack`, enforced by the driver.
    """

    def setUp(self):
        from heurena_server.core import packs
        self.pack = packs.load_pack(judge_loader.pack_dir("gomoku-reverse"))
        self.limits = self.pack.limits

    def test_cpu_is_five_seconds(self):
        self.assertEqual(self.limits["cpuMs"], 5_000)

    def test_memory_is_512_mb_per_player(self):
        """Raised from 128 when the platform moved to 512 MB per player.
        Each player has its own box now, so this is
        the box's `--cg-mem`, not a share of a total."""
        self.assertEqual(self.limits["playerMemMb"], 512)

    def test_a_player_hang_is_caught_before_the_evaluation_dies(self):
        """The two wall clocks, and which one is meant to fire.

        `test_renju_limits.py` asserts this for the ordinary pack. That was
        the whole problem once: the assertion existed, pointed at `gomoku`
        only, and this pack had `wallMs: 60000` against an evaluation clock of
        40000 ms -- so a hung player took the entire evaluation down as
        `wall_killed` instead of losing the game.

        The constraint is a **max**, not a sum: both players are spawned
        together and each one's clock starts at its own spawn.
        """
        from heurena_server.core import packs

        per_player = self.limits["wallMs"]
        budget = self.pack.evaluation_ms
        overhead = 5_000          # discover, collect facts, POST, plenty
        self.assertLess(
            per_player + overhead, budget,
            f"a hung player needs {per_player} ms plus reporting to finish "
            f"inside the evaluation's {budget} ms, or the outer clock fires "
            f"first and the result is wall_killed instead of naming the side")

    def test_the_player_wall_clock_is_far_above_the_cpu_limit(self):
        self.assertGreaterEqual(
            self.limits["wallMs"], self.limits["cpuMs"] * 4)

    def test_the_judge_no_longer_carries_its_own_limits(self):
        """Contract §三: one number, one home. A judge with a `LIMITS` can
        disagree with `meta.json` silently, because nothing reads its copy."""
        self.assertFalse(
            hasattr(judge, "LIMITS"),
            "judge.py still declares LIMITS; the numbers belong in meta.json")
        self.assertFalse(
            hasattr(judge, "total_memory_mb"),
            "judge.py still reads totalMemoryMb from meta.json; that field is "
            "gone (each player's box has its own --cg-mem)")


class TestAFullGame(unittest.TestCase):
    """The judge's play loop, driven by scripted players.

    The rule tests above cover `evaluate`; this covers the mapping from its
    three loss values to the platform's `a_win` / `b_win`, which is where a
    "reverse" bug would show up as the wrong player winning.
    """

    class FakePlayer:
        def __init__(self, *answers):
            self.answers = list(answers)
            self.killed = False

        def write(self, text):
            pass

        def read_line(self, max_bytes=64):
            return self.answers.pop(0) if self.answers else None

        def kill(self):
            self.killed = True

        def wait(self):
            return {"status": "ok", "exitCode": 0, "signal": None,
                    "cpuMs": 1.0, "wallMs": 2.0, "memPeakKb": 1000,
                    "reason": "", "stderrTail": ""}

    def play(self, *, black, a, b):
        return judge.play(
            {"a": self.FakePlayer(*a), "b": self.FakePlayer(*b)},
            black, "seed")

    def test_the_player_who_makes_five_loses(self):
        """Black completes five on its fifth move and loses the game."""
        result = self.play(
            black="a",
            a=["move 3 0", "move 3 1", "move 3 2", "move 3 3", "move 3 4"],
            b=["move 8 0", "move 8 1", "move 8 2", "move 8 3"],
        )
        self.assertEqual(result["result"], "b_win",
                         "the mover made five, so the opponent wins")
        self.assertEqual(result["loser"], "a")
        self.assertEqual(result["winner"], "b")
        self.assertEqual(result["reason"], "reversed:five")
        self.assertNotIn("foul", result,
                         "five is not a foul shape -- it is checked first")

    def test_white_making_five_loses_the_white_game(self):
        """White (player b) completes five and loses to a.

        `a`'s stones are scattered on purpose: if they formed a line, `a`
        would complete five first (black moves first) and the test would be
        measuring the wrong player.
        """
        result = self.play(
            black="a",
            a=["move 0 0", "move 2 2", "move 4 4", "move 6 6", "move 8 8"],
            b=["move 3 0", "move 3 1", "move 3 2", "move 3 3", "move 3 4"],
        )
        self.assertEqual(result["result"], "a_win")
        self.assertEqual(result["loser"], "b")
        self.assertEqual(result["reason"], "reversed:five")

    def test_an_illegal_move_still_loses_normally(self):
        """Reverse changes what five means; it does not make foul play win."""
        result = self.play(
            black="a",
            a=["move 3 3", "move 3 3"],      # second move onto its own stone
            b=["move 8 0"],
        )
        # `a` (black) played the illegal move, so `a` loses -- `b_win`.
        self.assertEqual(result["result"], "b_win")
        self.assertEqual(result["loser"], "a")
        self.assertEqual(result["reason"], "illegal_move")

    def test_an_overline_records_its_shape(self):
        """Same `foul` field the ordinary pack records, same value.

        `lose_overline` used to skip the field: the branch only filled it for
        `lose_foul`, so a reader of the outcome could not tell a six from a
        double three without parsing `reason`.
        """
        result = self.play(
            black="a",
            a=["move 0 3", "move 2 3", "move 4 3", "move 1 3",
               "move 5 3", "move 3 3"],
            b=["move 9 0", "move 9 2", "move 9 4", "move 9 6",
               "move 9 8", "move 8 0"],
        )
        self.assertEqual(result["reason"], "reversed:overline")
        self.assertEqual(result["foul"], "overline")

    def test_a_double_three_records_its_shape(self):
        result = self.play(
            black="a",
            a=["move 1 3", "move 2 3", "move 3 1", "move 3 2", "move 3 3"],
            b=["move 0 0", "move 0 2", "move 0 4", "move 0 6", "move 0 8"],
        )
        self.assertEqual(result["reason"], "reversed:foul")
        self.assertEqual(result["foul"], "three_three")

    def test_a_forfeit_still_loses(self):
        """A player that stops answering forfeits -- and a forfeit is a loss."""
        result = self.play(
            black="a",
            a=["move 3 0"],
            b=[],                             # b never answers
        )
        self.assertEqual(result["result"], "a_win")
        self.assertEqual(result["loser"], "b")
        self.assertTrue(result["reason"].startswith("forfeit:"))


class TestDiagnosisReachesTheViewer(unittest.TestCase):
    """`data` carries why the game ended, not the evidence (L57).

    A spectator needs "your program crashed on the first move"; the stack
    trace is for whoever is debugging the submission, and it stays in the
    outcome's `players` block, out of the viewer payload.
    """

    def annotate(self, outcome):
        judge._annotate_view(outcome)
        return outcome

    def test_a_violation_names_the_violator_and_the_status(self):
        out = self.annotate({
            "result": "a_violation", "reason": "crashed",
            "violator": "a", "deathStatus": "nonzero_exit",
            "detail": "a died before the first move: child_gone",
            "data": {"board": []},
        })
        self.assertEqual(out["data"]["violator"], "a")
        self.assertEqual(out["data"]["deathStatus"], "nonzero_exit")
        self.assertEqual(out["data"]["detail"],
                         "a died before the first move: child_gone")

    def test_a_clean_game_gets_no_violation_fields(self):
        out = self.annotate({"result": "b_win", "reason": "reversed:five",
                             "data": {"board": []}})
        for field in ("violator", "deathStatus", "detail"):
            self.assertNotIn(field, out["data"])

    def test_stderr_never_enters_data(self):
        out = self.annotate({
            "result": "a_violation", "reason": "crashed", "violator": "a",
            "players": {"a": {"stderrTail": "Traceback...", "exitCode": 1}},
            "data": {"board": []},
        })
        self.assertNotIn("stderrTail", out["data"])
        self.assertNotIn("players", out["data"])

    def test_an_outcome_without_data_is_left_alone(self):
        out = self.annotate({"result": "a_violation", "violator": "a"})
        self.assertNotIn("data", out)


class TestABlockedFourIsNotOpen(unittest.TestCase):
    """Regression: an opponent stone counted as an open end.

    `_makes_open_four` required the two points outside the window to be
    "not mine" -- so a four blocked by an opponent stone was scored as an
    unstoppable open four, a closed three was reported as an open three, and
    two of those made a double-three foul on a position with no foul in it.

    Found on record 1340, where white's last move at (2,6) was called
    three_three with black stones closing both "open" ends.
    """

    def test_a_four_blocked_by_the_opponent_is_not_open(self):
        board = renju.new_board(11)
        # White at 4,5,6,7 on row 5 with a gap at 5,5; black at 5,8 seals it.
        for c in (4, 6, 7, 8):
            board[5][c] = renju.WHITE
        board[5][10] = renju.BLACK
        board[5][3] = renju.BLACK
        self.assertFalse(
            renju._makes_open_four(board, 5, 4, 0, 1, renju.WHITE),
            "a four with an opponent on either side is closed, not open")

    def test_the_shape_from_record_1340_is_not_a_foul(self):
        """The exact position the judge wrongly penalised."""
        board = renju.new_board(11)
        stones = {
            (0,0): "b", (0,1): "w", (0,2): "b", (0,3): "b", (0,5): "w",
            (0,6): "b", (0,7): "w", (0,8): "b", (0,9): "b", (0,10): "b",
            (1,1): "b", (1,7): "w", (1,8): "b", (1,9): "b", (1,10): "b",
            (2,0): "w", (2,1): "b", (2,6): "w", (2,8): "w", (2,9): "w",
            (2,10): "b",
            (3,0): "w", (3,3): "w", (3,9): "b", (3,10): "w",
        }
        for (r, c), colour in stones.items():
            board[r][c] = renju.BLACK if colour == "b" else renju.WHITE
        self.assertIsNone(renju.foul(board, 2, 6, renju.WHITE),
                          "white at (2,6) commits no foul")
        self.assertIsNone(renju.evaluate(board, 2, 6, renju.WHITE))


if __name__ == "__main__":
    unittest.main()


class TestInternalErrorIsAnEvaluationFailure(unittest.TestCase):
    """An internal_error fact is the platform's fault, not a player loss."""

    class DeadPlayer:
        def __init__(self, status):
            self.status = status
            self.killed = False

        def write(self, text):
            pass

        def read_line(self, max_bytes=64):
            raise judge.Violation("p", "child_gone")

        def kill(self):
            self.killed = True

        def wait(self):
            return {"status": self.status, "exitCode": 0, "signal": None,
                    "cpuMs": 1.0, "wallMs": 2.0, "memPeakKb": 1000,
                    "reason": "isolate failed", "stderrTail": ""}

    def test_an_internal_error_fact_marks_evaluation_failed(self):
        a = self.DeadPlayer("internal_error")
        b = self.DeadPlayer("killed")
        outcome = judge.play({"a": a, "b": b}, "a", "seed")
        outcome["players"] = {"a": judge._player_facts(a),
                              "b": judge._player_facts(b)}
        judge._refine(outcome)
        self.assertTrue(outcome.get("evaluationFailed"))
        self.assertEqual(outcome.get("reason"), "player_internal_error")
        self.assertNotIn("result", outcome)
