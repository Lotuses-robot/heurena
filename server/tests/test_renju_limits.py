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

PACK = judge_loader.pack_dir("gomoku")
judge = judge_loader.load_judge(name="renju_judge_limits")
rpc_client = judge_loader.rpc_client()


class DeadPlayer:
    """A handle whose process died the way unisolate reports it.

    Two separate things, and conflating them is what made the first version
    of these tests wrong:

      `cause`    what the judge sees on the socket -- "eof" for a closed
                 output, or a Violation kind for a killed process
      `status`   what `wait()` reports afterwards -- `cpu_exceeded`,
                 `wall_exceeded`, `nonzero_exit`, `ok`, ...

    A process can close its output (`eof`) and still have died from
    `nonzero_exit`; that is exactly the case the judge has to get right.
    """

    def __init__(self, cause, *answers, status=None):
        self.cause = cause
        self.answers = list(answers)
        self.status = status or ("ok" if cause == "eof" else cause)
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


def run(a_cause, b_cause, *, black="a", a_status=None, b_status=None):
    """Play, then apply the facts-driven verdict.

    `play` alone reports `forfeit:died` -- it only knows the socket went
    quiet. `_refine` is what reads the facts and decides loss-versus-
    violation, so a test about limits has to run both.

    `a_status` / `b_status` override what `wait()` reports. A process that
    stops answering (`child_gone`) is usually killed by a limit, so
    `cpu_exceeded` is the default for that cause -- but the tests that care
    about a specific limit say so.
    """
    a = DeadPlayer(a_cause, status=a_status or
                   ("cpu_exceeded" if a_cause == "child_gone" else None))
    b = DeadPlayer(b_cause, status=b_status or
                   ("cpu_exceeded" if b_cause == "child_gone" else None))
    outcome = judge.play({"a": a, "b": b}, black, "seed")
    outcome["players"] = {"a": judge._player_facts(a),
                          "b": judge._player_facts(b)}
    judge._refine(outcome)
    return outcome, a, b


class TestKilledPlayersLoseTheGame(unittest.TestCase):
    """A program that stopped playing loses the game. Not the contest.

    `a_violation` / `b_violation` freeze the submission and abort that
    player's match on the track (L22/L25), so settling "my search ran one
    second too long" as a violation costs someone everything that is left.
    Running out of CPU, memory or wall clock, or crashing, is a game loss.

    **This class asserted the opposite until 2026-11-26.** `_blame` rewrote
    every one of these into a violation while `play`'s own docstring said they
    were losses -- and seven games in the production database had been settled
    as `limit:cpu` violations before anyone noticed.

    Only unreadable output is still a violation; see
    `TestUnreadableOutputIsAViolation`.
    """

    def test_a_cpu_exhausted_player_loses(self):
        outcome, _, _ = run("child_gone", "eof")
        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertNotIn("violator", outcome)
        # The cause is still named, so the player can tell what happened.
        self.assertEqual(outcome["reason"], "limit:cpu")
        self.assertEqual(outcome["deathStatus"], "cpu_exceeded")

    def test_a_crashed_player_loses(self):
        a = DeadPlayer("eof", status="nonzero_exit")
        b = DeadPlayer("eof", status="killed")
        outcome = judge.play({"a": a, "b": b}, "a", "seed")
        outcome["players"] = {"a": judge._player_facts(a),
                              "b": judge._player_facts(b)}
        judge._refine(outcome)
        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertNotIn("violator", outcome)
        self.assertEqual(outcome["reason"], "crashed")

    def test_the_verdict_does_not_depend_on_a_sandbox_race(self):
        """When a player dies and the judge kills the other one moments later,
        the record of *why* is whichever arrived first. Measured: `kill()`
        0 ms after the child died reads `killed`; 50 ms later reads
        `nonzero_exit`. Same submission, different `deathStatus` -- and the
        verdict must not move with it."""
        a = DeadPlayer("eof", status="killed")
        b = DeadPlayer("eof", status="killed")
        outcome = judge.play({"a": a, "b": b}, "a", "seed")
        outcome["players"] = {"a": judge._player_facts(a),
                              "b": judge._player_facts(b)}
        judge._refine(outcome)
        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertNotIn("violator", outcome)
        self.assertEqual(outcome["reason"], "unresponsive")

    def test_a_died_player_with_no_facts_at_all_still_loses(self):
        """`_player_facts` can fail; the verdict must survive that."""
        a = DeadPlayer("eof")
        b = DeadPlayer("eof")
        outcome = judge.play({"a": a, "b": b}, "a", "seed")
        outcome["players"] = {}          # collection failed entirely
        judge._refine(outcome)
        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertNotIn("violator", outcome)

    def test_the_loss_is_charged_to_the_side_that_stopped(self):
        """Whoever stopped answering loses, whichever side they are on."""
        a = DeadPlayer("eof", status="nonzero_exit")
        b = DeadPlayer("child_gone")
        outcome = judge.play({"a": a, "b": b}, "a", "seed")
        outcome["players"] = {"a": judge._player_facts(a),
                              "b": judge._player_facts(b)}
        judge._refine(outcome)
        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertNotIn("violator", outcome)


class TestGameResultsAreNotViolations(unittest.TestCase):
    """Losing at the game is not misbehaving.

    An illegal move or a pass on a non-full board is a game result: the
    program worked, the move was wrong. Freezing the submission would cost a
    player the rest of the contest over one bad move.
    """

    def test_an_illegal_move_is_a_loss(self):
        a = DeadPlayer("eof", "move 0 0", "move 0 0")
        b = DeadPlayer("eof", "move 1 1")
        outcome = judge.play({"a": a, "b": b}, "a", "seed")
        judge._refine(outcome)
        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertNotIn("violator", outcome)

    def test_a_pass_on_a_non_full_board_is_a_loss(self):
        a = DeadPlayer("eof", "pass")
        b = DeadPlayer("eof", "move 1 1")
        outcome = judge.play({"a": a, "b": b}, "a", "seed")
        judge._refine(outcome)
        self.assertEqual(outcome["result"], "b_win", outcome)
        self.assertNotIn("violator", outcome)


class TestUnreadableOutputIsAViolation(unittest.TestCase):
    """Printing something the protocol does not allow means the program is
    broken, the same as crashing -- so it freezes too."""

    def test_a_line_the_protocol_does_not_allow(self):
        a = DeadPlayer("eof", "hello there")
        b = DeadPlayer("eof", "move 1 1")
        outcome = judge.play({"a": a, "b": b}, "a", "seed")
        judge._refine(outcome)
        self.assertEqual(outcome["result"], "a_violation", outcome)
        self.assertEqual(outcome["violator"], "a")
        self.assertEqual(outcome["reason"], "protocol:unreadable")


class TestEndNotice(unittest.TestCase):
    """Both sides are told the game is over before they are killed."""

    def test_both_sides_receive_an_end_line(self):
        outcome, a, b = run("eof", "eof")
        for handle, side in ((a, "a"), (b, "b")):
            self.assertTrue(
                any(line.startswith("end") for line in handle.written),
                f"{side} was never told the game ended: {handle.written}")

    def test_the_end_line_does_not_announce_a_winner(self):
        """It cannot, and trying would be a lie half the time.

        `play` sends the notice before `_refine` has read the facts, and
        `_refine` can still turn the result into a violation. Telling a side
        "you won" and then settling the game as void is worse than saying
        nothing.
        """
        _, a, b = run("child_gone", "eof")
        for handle in (a, b):
            ends = [line for line in handle.written if line.startswith("end")]
            self.assertEqual(ends, ["end"], handle.written)

    def test_the_notice_is_sent_before_the_kill(self):
        handles = {"a": DeadPlayer("eof"), "b": DeadPlayer("eof")}
        judge._notify(handles, "a_win")
        for handle in handles.values():
            self.assertFalse(handle.killed, "notify must not kill")
            self.assertIn("end", handle.written)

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
    """The clocks, as `checkpack` reads them out of `meta.json`.

    **Rewritten for the isolate migration.** These assertions used to read the
    judge's own `LIMITS` constant and `judge.total_memory_mb()`. Both are gone:
    the numbers live in `meta.json` once, `checkpack` checks them, the driver
    enforces them (contract §三). The invariants survive; only their source
    moved.

    The memory half of the old class is **not** here any more, because the
    problem it described cannot happen. It existed to keep two players and the
    judge from crowding one evaluation cgroup. Under isolate each player has
    its own box with its own `--cg-mem = playerMemMb`, so there is no shared
    total to overflow -- `checkpack._check_budget` says so in as many words.

    A player's own limits are still the player's problem: `cpu_exceeded`,
    `mem_exceeded`, `wall_exceeded` are losses, not violations.
    """

    def setUp(self):
        from heurena_server.core import packs
        self.pack = packs.load_pack(PACK)
        self.limits = self.pack.limits

    def test_a_player_hang_is_caught_before_the_evaluation_dies(self):
        """The two wall clocks, and which one is meant to fire.

        Both players are spawned together and each one's clock starts at its
        own spawn. So the constraint is a **max**, not a sum:

            player wallMs + report overhead < evaluation wallMs

        The evaluation's clock is the outer one -- the driver's own
        self-preservation. It should never fire in normal operation: if it
        does, the whole evaluation is killed as `wall_killed`, a failed
        evaluation rather than a loss for whoever was playing.

        A player's clock is the inner one. It fires when one program hangs,
        and the judge can still report *which side*.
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
        """A player doing real work must hit `cpuMs`, never `wallMs`.

        The wall clock exists for a program that does nothing at all -- it
        holds no CPU, so `cpu_exceeded` can never fire. A normal game must
        finish with plenty of wall time to spare.
        """
        self.assertGreaterEqual(
            self.limits["wallMs"], self.limits["cpuMs"] * 4,
            "wallMs must leave a normal game room to run")

    def test_checkpack_agrees_that_the_pack_is_fine(self):
        """The invariants above are also the checker's job; this proves the
        two have not drifted apart."""
        from heurena_server.core import checkpack

        report = checkpack.check(PACK)
        self.assertEqual(report.errors, [], f"checkpack reports {report.errors}")


if __name__ == "__main__":
    unittest.main()

class TestInternalErrorIsAnEvaluationFailure(unittest.TestCase):
    """An internal_error fact is the platform's fault, not a player loss."""

    def test_an_internal_error_fact_marks_evaluation_failed(self):
        a = DeadPlayer("child_gone", status="internal_error")
        b = DeadPlayer("eof", status="killed")
        outcome = judge.play({"a": a, "b": b}, "a", "seed")
        outcome["players"] = {"a": judge._player_facts(a),
                              "b": judge._player_facts(b)}
        judge._refine(outcome)
        self.assertTrue(outcome.get("evaluationFailed"))
        self.assertEqual(outcome.get("reason"), "player_internal_error")
        self.assertNotIn("result", outcome)
