"""A compiled submission that will not build is a violation, not a loss.

The rule and its reason:

* A program that does not compile cannot play. Freezing it is what makes the
  contest better off -- otherwise it stays in the pool and costs one evaluation
  per game until somebody resubmits (L22/L25).
* The judge learns this from **exit code 2 with no signal**, which only the
  runner can produce: after a successful build `os.execv` replaces the runner,
  so a player's own exit code arrives with the runner gone. Measured
  2026-11-25: a good build answered and exited 0, a broken one exited 2, and a
  program that did `return 3` exited 3.

These tests pin both halves of that condition, because dropping either one
turns a design guarantee back into a convention.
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


class TestBuildFailureIsAViolation(unittest.TestCase):
    def test_exit_two_with_no_signal_blames_the_player(self):
        for pack in PACKS:
            outcome = verdict(pack, exit_code=2, signal=None)
            self.assertEqual(outcome["result"], "a_violation", pack)
            self.assertEqual(outcome["violator"], "a", pack)
            self.assertEqual(outcome["reason"], "compile_failed", pack)

    def test_the_viewer_is_told_it_was_a_build_failure(self):
        """A player can fix a build error without reading anything else."""
        outcome = verdict("gomoku", exit_code=2, signal=None)
        self.assertTrue(outcome["data"].get("compileFailed"))
        self.assertEqual(outcome["data"]["violator"], "a")


class TestTheConditionIsExact(unittest.TestCase):
    def test_exit_two_from_a_signal_is_not_a_build_failure(self):
        """A killed process can inherit exit code 2 by accident.

        `signal is None` is what separates "the runner exited 2" from "the
        kernel killed something and the code happened to be 2".
        """
        outcome = verdict("gomoku", exit_code=2, signal=9, status="signaled")
        self.assertNotEqual(outcome["reason"], "compile_failed", outcome)
        self.assertEqual(outcome["result"], "a_violation")   # still a violation

    def test_a_normal_crash_is_not_a_build_failure(self):
        outcome = verdict("gomoku", exit_code=1, signal=None)
        self.assertNotEqual(outcome["reason"], "compile_failed", outcome)
        self.assertEqual(outcome["reason"], "crashed")

    def test_a_programs_own_exit_two_after_a_good_build(self):
        """A compiled program that exits 2 *is* reported as a build failure.

        This is the documented cost of the convention: the runner is gone
        after `execv`, so the judge cannot tell a successful build from a
        failed one by exit code alone. It is accepted because a program that
        compiles and then exits 2 is already broken -- and it is still a
        violation either way, so the frozen outcome is the same.
        """
        outcome = verdict("gomoku", exit_code=2, signal=None, status="nonzero_exit")
        self.assertEqual(outcome["reason"], "compile_failed")


class TestWhatTheJudgeHandsTheSandbox(unittest.TestCase):
    def test_the_judge_loads_the_player_by_glob_not_by_name(self):
        """Dispatch names the file after the language, so the judge must not
        assume `.py`."""
        for pack in PACKS:
            path = os.path.join(judge_loader.pack_dir(pack), "judge.py")
            with open(path, encoding="utf-8") as f:
                source = f.read()
            self.assertIn("glob", source, pack)
            self.assertNotIn('player_{side}.py', source, pack)

    def test_the_shared_table_offers_a_command_for_every_language(self):
        table = judge_loader.languages()
        for name, language in table.LANGUAGES.items():
            command = language.command()
            self.assertTrue(command, name)
            self.assertIsInstance(command, list, name)
            self.assertTrue(all(isinstance(part, str) for part in command))
            # spawn() runs this inside the cage, so it must be a name on the
            # fixed PATH, not a path only this machine has.
            self.assertFalse(command[0].startswith("/"), name)

    def test_compiled_languages_ship_a_runner(self):
        table = judge_loader.languages()
        cpp = table.LANGUAGES["cpp"]
        files = cpp.files("int main(){}")
        self.assertIn("runner.py", files)
        self.assertIn("main.cpp", files)
        self.assertIn("execv", files["runner.py"])

    def test_interpreted_languages_ship_only_the_source(self):
        table = judge_loader.languages()
        files = table.LANGUAGES["python"].files("print(1)")
        self.assertEqual(set(files), {"main.py"})

    def test_compiled_languages_get_more_memory(self):
        """Compile peak measured at 185 MB; 256 leaves nothing to run in."""
        table = judge_loader.languages()
        base = {"cpuMs": 10_000, "wallMs": 60_000, "memMb": 256, "procLimit": 8}
        self.assertEqual(table.LANGUAGES["python"].limits(base), base)
        self.assertGreaterEqual(table.LANGUAGES["cpp"].limits(base)["memMb"], 512)

    def test_an_unknown_suffix_raises(self):
        """Falling back to Python would run a C++ file through the Python
        interpreter and report syntax errors about the wrong language."""
        table = judge_loader.languages()
        with self.assertRaises(KeyError):
            table.for_name("player_a.rs")


if __name__ == "__main__":
    unittest.main()