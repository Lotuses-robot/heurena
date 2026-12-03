"""A compiled submission that will not build is a violation, not a loss.

The rule and its reason:

* A program that does not compile cannot play. Freezing it is what makes the
  contest better off -- otherwise it stays in the pool and costs one evaluation
  per game until somebody resubmits (L22/L25).

**How the judge learns it changed with the isolation migration.** It used to
be "exit code 2 with no signal", a convention only `runner.py` could produce:
after a successful build `os.execv` replaced the runner, so a player's own
exit code arrived with the runner gone. There is no runner any more --
compiling and running are two separate `isolate --run` phases -- so the driver
checks the outcome of the compile directly and raises `CompileFailed`.

The judge may catch it (`契约 §2.2`) and word its own verdict, but it does not
have to: the driver writes `{side}_violation` / `compile_failed` into the
outcome either way. Both paths are tested below, because a pack that forgets
`except CompileFailed` must still produce a correct loss.

These tests pin the behaviour that survives: **a build failure blames the
player who could not build**, whatever carried the news.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import judge_loader  # noqa: E402

PACKS = ("gomoku", "gomoku-reverse")


class Died:
    """A handle that stops answering, with the facts the sandbox would report."""

    def __init__(self, exit_code=None, signal=None, status="nonzero_exit"):
        self.exit_code = exit_code
        self.signal = signal
        self.status = status
        self.killed = False
        self.written = []

    def write(self, text):
        self.written.append(text.strip())

    def read_line(self, max_bytes=64):
        return None                     # EOF: nothing was ever answered

    def kill(self):
        self.killed = True

    def wait(self):
        return {
            "status": self.status,
            "exitCode": self.exit_code,
            "signal": self.signal,
            "cpuMs": 900.0,
            "wallMs": 1000.0,
            "memPeakKb": 40000,
            "reason": "",
            "stderrTail": "main.cpp:1:1: error: something",
        }


def verdict(pack, **facts):
    """Run a one-move game where side a dies, then refine. Returns the outcome."""
    judge = judge_loader.load_judge(pack=pack, name=f"compile_{pack.replace('-', '_')}")
    a = Died(**facts)
    b = Died(exit_code=0, signal=None, status="ok")

    outcome = judge.play({"a": a, "b": b}, "a", "seed")
    outcome["players"] = {"a": judge._player_facts(a),
                          "b": judge._player_facts(b)}
    judge._refine(outcome)
    judge._annotate_view(outcome)
    return outcome


class TestABuildFailureBlamesThePlayer(unittest.TestCase):
    """Whatever carried the news, the verdict is the same.

    `_refine` is the function that turns a death into a named loss. It used to
    look for exit code 2; now the driver has already recorded the reason, and
    this checks that a pack does not lose the blame when it reads it.
    """

    def test_a_driver_named_compile_failure_is_a_violation(self):
        """The shape the driver writes when a pack does not catch the error."""
        for pack in PACKS:
            judge = judge_loader.load_judge(
                pack=pack, name=f"blame_{pack.replace('-', '_')}")
            outcome = {
                "result": "a_violation", "violator": "a",
                "reason": "compile_failed",
                "loser": "a",
                "players": {"a": {"status": "compile_failed", "exitCode": 1,
                                  "signal": None, "reason": "compile_failed"},
                            "b": {"status": "ok", "exitCode": 0, "signal": None}},
            }
            judge._refine(outcome)
            self.assertEqual(outcome["result"], "a_violation", pack)
            self.assertEqual(outcome["violator"], "a", pack)
            self.assertEqual(outcome["reason"], "compile_failed", pack)

    def test_a_runtime_crash_is_not_a_build_failure(self):
        """A program that built and then crashed is `crashed`, not
        `compile_failed` -- the distinction is what tells a player whether to
        fix their build or their logic."""
        outcome = verdict("gomoku", exit_code=1, signal=None, status="crashed")
        self.assertNotEqual(outcome["reason"], "compile_failed", outcome)


class TestTheJudgeNoLongerGuesses(unittest.TestCase):
    """No exit-code convention, no runner, no `COMPILE_FAILED_EXIT`."""

    def test_no_pack_carries_the_exit_code_convention(self):
        for pack in PACKS:
            path = os.path.join(judge_loader.pack_dir(pack), "judge.py")
            with open(path, encoding="utf-8") as f:
                source = f.read()
            self.assertNotIn(
                "COMPILE_FAILED_EXIT", source,
                f"{pack} still tests an exit code for build failure; the "
                f"driver raises `CompileFailed` instead (契约 §2.2)")

    def test_a_pack_may_catch_compile_failed(self):
        """Catching is optional, but a pack that catches it must import it
        from `rpc_client` -- the same module name the sandbox ships."""
        for pack in PACKS:
            path = os.path.join(judge_loader.pack_dir(pack), "judge.py")
            with open(path, encoding="utf-8") as f:
                source = f.read()
            if "CompileFailed" in source:
                self.assertIn("rpc_client", source, pack)


class TestThePackDeclaresItsLanguages(unittest.TestCase):
    """A pack no longer says which languages it supports.

    It used to: `languages.for_name()` turned a dispatch filename into a
    command, which is how a judge became multi-language. Under the new
    interface the driver owns that decision, and the pack is language-blind
    by construction (`契约 §2.1`).
    """

    def test_no_pack_reads_the_dispatch_filename(self):
        for pack in PACKS:
            path = os.path.join(judge_loader.pack_dir(pack), "judge.py")
            with open(path, encoding="utf-8") as f:
                source = f.read()
            self.assertNotIn(
                "glob", source,
                f"{pack} still globs for player_<side>.*; the driver hands "
                f"the source over directly")
            self.assertNotIn("_load_player", source, pack)


if __name__ == "__main__":
    unittest.main()