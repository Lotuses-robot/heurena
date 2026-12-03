"""The renju judge, driven with fake players.

`play()` takes two handles and never touches the network, so a whole game is
testable in microseconds. That matters for the same reason the rule module
does: this is where a result gets *decided*, and the two facts a result
carries -- who won, and why -- came apart once already in the other judge.

The tests also pin the shape of the returned outcome, because the platform
stores it verbatim for later inspection and a renderer will read it. Anything
a person would want to see about a finished game (every move, the final board,
who took how long) must be in there.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import judge_loader

PACK = judge_loader.pack_dir("gomoku")
judge = judge_loader.load_judge(name="renju_judge_rules")
rpc_client = judge_loader.rpc_client()


class FakePlayer:
    """A handle answering from a scripted list of lines.

    Running out of script is a closed output, which the judge reports as the
    side forfeiting -- useful and not what most tests want.
    """

    def __init__(self, *answers):
        self.answers = list(answers)
        self.seen = []
        self.killed = False

    def write(self, text):
        self.seen.append(text.strip())

    def read_line(self, max_bytes=64):
        return self.answers.pop(0) if self.answers else None

    def kill(self):
        self.killed = True

    def wait(self):
        return {"status": "ok", "exitCode": 0, "signal": None, "cpuMs": 1.0,
                "wallMs": 2.0, "memPeakKb": 1000, "reason": "",
                "stderrTail": ""}


def played(*, black, a, b, seed="seed"):
    return judge.play({"a": FakePlayer(*a), "b": FakePlayer(*b)}, black, seed)


class TestOutcomeShape(unittest.TestCase):
    """What a renderer and a person need is all present."""

    def setUp(self):
        self.outcome = played(
            black="a",
            a=["move 0 0", "move 0 1", "move 0 2", "move 0 3", "move 0 4"],
            b=["move 1 0", "move 1 1", "move 1 2", "move 1 3"])

    def test_the_result_is_one_of_the_legal_verdicts(self):
        self.assertIn(self.outcome["result"],
                      {"a_win", "b_win", "draw", "a_violation", "b_violation"})

    def test_it_names_who_had_black(self):
        self.assertEqual(self.outcome["black"], "a")

    def test_every_move_is_recorded_in_order(self):
        self.assertEqual(self.outcome["moves"],
                         [[0, 0], [1, 0], [0, 1], [1, 1], [0, 2], [1, 2],
                          [0, 3], [1, 3], [0, 4]])

    def test_the_final_board_is_recorded(self):
        board = self.outcome["board"]
        self.assertEqual(len(board), judge.SIZE)
        self.assertEqual(board[0][:5], ["b", "b", "b", "b", "b"])
        self.assertEqual(board[1][:4], ["w", "w", "w", "w"])
        self.assertEqual(board[2][0], "")

    def test_the_seed_is_recorded(self):
        self.assertEqual(self.outcome["seed"], "seed")

    def test_per_side_move_counts_are_recorded(self):
        timing = self.outcome["timing"]
        self.assertEqual(timing["a"]["moves"], 5)
        self.assertEqual(timing["b"]["moves"], 4)

    def test_the_outcome_stays_well_under_the_platform_cap(self):
        import json
        size = len(json.dumps(self.outcome, ensure_ascii=False).encode())
        self.assertLess(size, 64 * 1024,
                        "the platform caps an outcome at 1 MB; a long game "
                        "must not approach it")


class TestWin(unittest.TestCase):
    def test_five_in_a_row_wins_for_the_side_that_placed_it(self):
        outcome = played(
            black="a",
            a=["move 0 0", "move 0 1", "move 0 2", "move 0 3", "move 0 4"],
            b=["move 1 0", "move 1 1", "move 1 2", "move 1 3"])
        self.assertEqual(outcome["result"], "a_win")
        self.assertEqual(outcome["reason"], "five_in_a_row")
        self.assertEqual(outcome["winner"], "a")

    def test_the_same_when_b_is_black(self):
        outcome = played(
            black="b",
            a=["move 1 0", "move 1 1", "move 1 2", "move 1 3"],
            b=["move 0 0", "move 0 1", "move 0 2", "move 0 3", "move 0 4"])
        self.assertEqual(outcome["result"], "b_win")
        self.assertEqual(outcome["black"], "b")


class TestForfeits(unittest.TestCase):
    def test_a_side_that_crashes_on_startup_loses(self):
        """A program that does not parse dies before reading a single line.

        The very first `write` raises, because the process exited during
        import. This used to escape `play` as an uncaught Violation, crash the
        judge, and be reported as `judge_crashed` -- which the platform cannot
        settle, so it created a replacement game and looped. Observed: 244
        failed records in one match, one per second.

        A dead player is a loss for that player, not a judge failure.
        """
        class DeadOnWrite:
            """Started, then gone -- what a syntax error looks like."""

            def __init__(self):
                self.written = []
                self.killed = False

            def write(self, text):
                raise rpc_client.Violation("p", "child_gone")

            def read_line(self, max_bytes=64):
                return None

            def kill(self):
                self.killed = True

            def wait(self):
                return {"status": "nonzero_exit", "exitCode": 1,
                        "signal": None, "cpuMs": 1.0, "wallMs": 1.0,
                        "memPeakKb": 100, "reason": "", "stderrTail": ""}

        alive = FakePlayer(*["move 5 5"] * 5)
        outcome = judge.play({"a": DeadOnWrite(), "b": alive}, "a", "seed")

        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertEqual(outcome["loser"], "a")
        self.assertEqual(outcome["reason"], "forfeit:died")
        self.assertIn("died before the first move", outcome["detail"])

    def test_the_same_when_the_dead_side_is_white(self):
        class DeadOnWrite(FakePlayer):
            def write(self, text):
                raise rpc_client.Violation("p", "child_gone")

        alive = FakePlayer(*["move 5 5"] * 5)
        # b is black, so white (a) is written second -- and `a` is dead.
        outcome = judge.play({"a": DeadOnWrite(), "b": alive}, "b", "seed")
        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertEqual(outcome["loser"], "a")

    def test_a_side_that_closes_its_output_loses(self):
        outcome = played(black="a", a=[], b=["move 5 5"])
        self.assertEqual(outcome["result"], "b_win")
        # `forfeit:died` -- `play` only knows the process stopped answering.
        # *Why* it died lives in the sandbox's post-mortem, which `main()`
        # folds in afterwards (`limit:cpu`, `crashed`, ...).
        self.assertEqual(outcome["reason"], "forfeit:died")
        self.assertEqual(outcome["loser"], "a")

    def test_an_unreadable_line_loses(self):
        outcome = played(black="a", a=["I resign"], b=["move 5 5"])
        self.assertEqual(outcome["result"], "b_win")
        self.assertEqual(outcome["reason"], "forfeit:unreadable")

    def test_an_illegal_move_loses(self):
        # a plays (0,0), then (0,0) again -- occupied.
        outcome = played(
            black="a",
            a=["move 0 0", "move 0 0"],
            b=["move 1 1"])
        self.assertEqual(outcome["result"], "b_win")
        self.assertEqual(outcome["reason"], "illegal_move")

    def test_an_out_of_board_move_loses(self):
        outcome = played(black="a", a=["move 99 99"], b=["move 1 1"])
        self.assertEqual(outcome["result"], "b_win")
        self.assertEqual(outcome["reason"], "illegal_move")


class TestForfeitIsNotAViolation(unittest.TestCase):
    def test_none_of_the_game_rules_produce_a_platform_violation(self):
        """A rule of the game is not misbehaviour.

        `a_violation` / `b_violation` freeze a submission and abort that
        player's match (L22/L25). Losing at renju must never do that --
        otherwise a bad game costs a player their whole contest.
        """
        cases = [
            played(black="a", a=[], b=["move 5 5"]),              # exited
            played(black="a", a=["garbage"], b=["move 5 5"]),     # unreadable
            played(black="a", a=["move 0 0", "move 0 0"], b=["move 1 1"]),
        ]
        for outcome in cases:
            self.assertNotIn("violation", outcome["result"], outcome)


class TestBlackFoul(unittest.TestCase):
    def test_black_losing_to_an_overline_is_reported_as_a_foul(self):
        # Black fills (0,0)(0,1)(0,2)(0,4)(0,5) first, then (0,3) closes the
        # gap and makes six. Playing them in order would complete five at the
        # fifth stone and the game would end before the sixth.
        outcome = played(
            black="a",
            a=["move 0 0", "move 0 1", "move 0 2", "move 0 4", "move 0 5",
               "move 0 3"],
            b=["move 1 0", "move 1 1", "move 1 2", "move 1 4", "move 1 5"])
        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertEqual(outcome["reason"], "foul:overline")
        self.assertEqual(outcome["foul"], "overline")
        self.assertEqual(outcome["loser"], "a")

    def test_black_losing_to_a_double_three_is_reported_as_a_foul(self):
        """Two open threes through the move: `.xxx.` across and down.

        The earlier version of this test placed black at (3,2)(3,3) and
        (1,4)(2,4) and called it a double three. It was not one: the vertical
        line had a white stone at (0,4), so that three was blocked at one end
        -- a closed three, which is not a foul. The test passed only because
        the open-four check treated an opponent stone as "open", the bug found
        on record 1340.

        This shape is the one `test_renju.py` already trusts: both lines are
        empty at both ends.
        """
        outcome = played(
            black="a",
            a=["move 1 3", "move 2 3", "move 3 1", "move 3 2", "move 3 3"],
            b=["move 0 0", "move 0 2", "move 0 4", "move 0 6"])
        self.assertEqual(outcome["reason"], "foul:forbidden", outcome)
        self.assertEqual(outcome["foul"], "forbidden")
        self.assertEqual(outcome["result"], "b_win")

    def test_white_is_never_fouled(self):
        """White's six in a row wins; it does not lose as black's would."""
        # b is black and plays the diversion; a is white and builds six.
        outcome = played(
            black="b",
            a=["move 0 0", "move 0 1", "move 0 2", "move 0 4", "move 0 5",
               "move 0 3"],
            b=["move 9 0", "move 9 1", "move 9 2", "move 9 4", "move 9 5",
               "move 9 6"])
        self.assertEqual(outcome["result"], "a_win", outcome)
        self.assertEqual(outcome["reason"], "five_in_a_row")
        self.assertNotIn("foul", outcome)


class TestPlayerFacts(unittest.TestCase):
    """`players` is filled by `main()`, not by `play()`.

    `play()` returns the game's outcome; collecting each process's post-mortem
    needs a real handle, so it happens in `main()` after the verdict. The
    functions below are tested directly -- driving them through `play()` would
    only test the fake.
    """

    def test_a_played_out_side_yields_its_facts(self):
        handle = FakePlayer()
        facts = judge._player_facts(handle)
        self.assertEqual(facts["status"], "ok")
        self.assertEqual(facts["exitCode"], 0)

    def test_a_wait_that_raises_becomes_an_error_field(self):
        class Broken(FakePlayer):
            def wait(self):
                raise RuntimeError("already reaped")

        facts = judge._player_facts(Broken())
        self.assertIn("error", facts,
                      "losing the diagnostics must not lose the verdict")

    def test_stderr_is_trimmed_before_it_goes_in_the_outcome(self):
        class Chatty(FakePlayer):
            def wait(self):
                return {"status": "ok", "stderrTail": "x" * 100_000}

        facts = judge._player_facts(Chatty())
        self.assertLessEqual(len(facts["stderrTail"]),
                             judge.STDERR_IN_OUTCOME)


if __name__ == "__main__":
    unittest.main()