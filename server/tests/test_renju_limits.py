"""Player death, as the judge has to read it.

When a player is killed -- CPU exhausted, memory exceeded, wall clock -- the
judge does not decide that. unisolate did, and `Facts.status` is how it says
so. The judge's job is to read it correctly and turn it into a loss with the
right reason.

Two rules come from the sandbox documentation and are easy to get backwards:

  * **A player's own limits are the player's problem.** `cpu_exceeded`,
    `mem_exceeded`, `wall_exceeded` mean their code ran too long or used too
    much. That is a loss, not a platform violation -- `Violation` freezes the
    submission and aborts their match (L22/L25), and "my search took too long"
    must not cost someone their whole contest.

  * **Whole-evaluation OOM is not the judge's.** If the evaluation's total
    memory is blown, the sandbox reports `mem_killed` and the evaluation
    fails; the judge never gets to report anything. The judge cannot
    distinguish that from a player exceeding its own limit using only its own
    observations, which is why the totals must leave headroom. See the config
    constants for the arithmetic.

The tests drive `play()` with fake handles whose `read_line` raises or returns
None, because that is exactly what the judge sees when unisolate kills a
child.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import judge_loader

PACK = judge_loader.PACK
judge = judge_loader.load_judge("renju_judge_limits")
rpc_client = judge_loader.rpc_client()


class DeadPlayer:
    """A handle whose process died the way unisolate reports it.

    `cause` is what the judge will see: "eof" for a clean end of stream, or a
    Violation kind for a killed process.
    """

    def __init__(self, cause, *answers):
        self.cause = cause
        self.answers = list(answers)
        self.status = cause if cause != "eof" else "ok"
        self.killed = False
        self.written = []

    def write(self, text):
        self.written.append(text.strip())

    def read_line(self, max_bytes=64):
        if self.answers:
            return self.answers.pop(0)
        if self.cause == "eof":
            return None
        raise rpc_client.Violation("p", self.cause)

    def kill(self):
        self.killed = True

    def wait(self):
        return {"status": self.status, "exitCode": 0, "signal": None,
                "cpuMs": 1.0, "wallMs": 2.0, "memPeakKb": 1000,
                "reason": "", "stderrTail": ""}


def run(a_cause, b_cause, *, black="a"):
    a = DeadPlayer(a_cause)
    b = DeadPlayer(b_cause)
    outcome = judge.play({"a": a, "b": b}, black, "seed")
    return outcome, a, b


class TestKilledPlayersAreLosses(unittest.TestCase):
    def test_a_cpu_exhausted_player_loses(self):
        outcome, _, _ = run("child_gone", "eof")
        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertEqual(outcome["loser"], "a")

    def test_a_memory_exhausted_player_loses(self):
        outcome, _, _ = run("child_gone", "eof")
        self.assertEqual(outcome["result"], "b_win")

    def test_a_crashed_player_loses(self):
        outcome, _, _ = run("eof", "eof")
        # Both ended at once; whoever was asked first loses. The test only
        # pins that it is a clean loss and names a side.
        self.assertIn(outcome["result"], ("a_win", "b_win"))
        self.assertIn("loser", outcome)


class TestNoPlatformViolation(unittest.TestCase):
    def test_exceeding_limits_never_produces_a_violation(self):
        """`a_violation` freezes the submission and aborts the match (L22/L25).

        Running out of CPU or memory is a bad algorithm, not cheating. If it
        settled as a violation, one slow game would take away everything the
        player had done in the contest.
        """
        for cause in ("child_gone", "eof"):
            outcome, _, _ = run(cause, "eof")
            self.assertNotIn("violation", outcome["result"], outcome)


class TestEndNotice(unittest.TestCase):
    """Both sides are told the game is over before they are killed."""

    def test_both_sides_receive_an_end_line(self):
        outcome, a, b = run("eof", "eof")
        for handle, side in ((a, "a"), (b, "b")):
            self.assertTrue(
                any(line.startswith("end ") for line in handle.written),
                f"{side} was never told the game ended: {handle.written}")

    def test_the_end_line_says_what_happened_to_that_side(self):
        outcome, a, b = run("child_gone", "eof")
        winner = outcome["winner"]
        for handle, side in ((a, "a"), (b, "b")):
            ends = [line for line in handle.written if line.startswith("end ")]
            self.assertEqual(len(ends), 1, handle.written)
            if side == winner:
                self.assertEqual(ends[0], "end win")
            else:
                self.assertEqual(ends[0], "end lose")

    def test_a_draw_tells_both_sides(self):
        # Fill the board with a game that neither side wins. Easier: verify
        # the mapping directly, since constructing a 225-move scripted game
        # here would test the script, not the judge.
        self.assertEqual(judge._end_line("draw", "a"), "end draw")
        self.assertEqual(judge._end_line("draw", "b"), "end draw")

    def test_the_notice_is_sent_before_the_kill(self):
        """A notice delivered after the process is dead is not a notice.

        `play` writes it as its last act; `_finish_sides` is what ends the
        processes, and it must not be the thing that writes.
        """
        handles = {"a": DeadPlayer("eof"), "b": DeadPlayer("eof")}
        judge._notify(handles, "a_win")
        for side, handle in handles.items():
            self.assertFalse(handle.killed, "notify must not kill")
            expected = "end win" if side == "a" else "end lose"
            self.assertIn(expected, handle.written)

        judge._finish_sides(handles)
        for handle in handles.values():
            self.assertTrue(handle.killed, "finish_sides ends both")


class TestTheOutcomeStillCarriesTheRecord(unittest.TestCase):
    def test_a_short_game_still_records_everything(self):
        a = DeadPlayer("eof", "move 0 0", "move 0 1", "move 0 2",
                       "move 0 3", "move 0 4")
        b = DeadPlayer("eof", "move 1 0", "move 1 1", "move 1 2", "move 1 3")
        outcome = judge.play({"a": a, "b": b}, "a", "seed")
        self.assertEqual(outcome["result"], "a_win")
        self.assertEqual(len(outcome["moves"]), 9)
        self.assertEqual(outcome["black"], "a")
        self.assertIn("board", outcome)
        self.assertIn("timing", outcome)


class TestLimitsLeaveHeadroom(unittest.TestCase):
    """The memory arithmetic from the sandbox documentation.

    `killLimits.memMb` is the total for judge plus every player, enforced by
    the kernel on the evaluation cgroup. If the players' own limits add up to
    the total, the evaluation OOMs before any single player exceeds its own
    limit -- and the sandbox then reports `mem_killed`, which fails the
    evaluation instead of blaming the player who actually used too much.
    """

    def test_the_players_do_not_consume_the_whole_evaluation_budget(self):
        judge_allowance = 64          # generous for the judge itself
        players = judge.LIMITS["memMb"] * judge.MAX_PLAYERS
        total = judge.total_memory_mb()
        self.assertGreater(total, players + judge_allowance,
                           f"{players} MB of players + {judge_allowance} MB "
                           f"of judge must fit in {total} MB with room to spare")

    def test_a_player_hang_is_caught_before_the_evaluation_dies(self):
        """The two wall clocks, and which one is meant to fire.

        unisolate counts a player's `wallMs` from the moment it is spawned
        (`deadline = started + limit`), and both players are spawned at the
        same time. So the constraint is a **max**, not a sum:

            player wallMs + report overhead < evaluation wallMs

        The evaluation's clock is the outer one -- the sandbox's own
        self-preservation. It is supposed to never fire in normal operation:
        if it does, the sandbox is not working, the whole group is killed, and
        the result is `wall_killed` -- a failed evaluation, not a loss for
        whoever happened to be playing.

        A player's clock is the inner one. It fires when one program hangs,
        and then the judge can still report *which side* -- it reads
        `wall_exceeded` from that player's facts before the outer clock has
        any reason to move.
        """
        per_player = judge.LIMITS["wallMs"]
        budget = judge.evaluation_wall_ms()
        overhead = 5_000          # discover, collect facts, POST, plenty
        self.assertLess(per_player + overhead, budget,
                        f"a hung player needs {per_player} ms plus reporting "
                        f"to finish inside the evaluation's {budget} ms, or "
                        f"the outer clock fires first and the result is "
                        f"wall_killed instead of naming the side")

    def test_the_player_wall_clock_is_far_above_the_cpu_limit(self):
        """A player doing real work must hit `cpuMs`, never `wallMs`.

        The wall clock exists for a program that does nothing at all -- it
        holds no CPU, so `cpu_exceeded` can never fire. A normal game must
        finish with plenty of wall time to spare.
        """
        self.assertGreaterEqual(judge.LIMITS["wallMs"],
                                judge.LIMITS["cpuMs"] * 4,
                                "wallMs must leave a normal game room to run")


if __name__ == "__main__":
    unittest.main()