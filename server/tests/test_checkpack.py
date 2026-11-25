"""`--check-pack` and the load-time checks it depends on.

Two kinds of test here, and they fail for different reasons:

* the **loader** now refuses a binary file at load instead of raising at
  dispatch -- a regression there means a 500 in the middle of a match;
* the **checker** must fail on a pack with each particular fault and pass on
  the real packs. A checker that misses a fault is a checker nobody runs, and
  one that reports a fault on a correct pack is worse: it trains the author
  to ignore the output.

Every fixture is built from the real `problems/gomoku`, because the point is
"what does this tool say about a pack that is actually used".
"""

import json
import os
import shutil
import tempfile
import unittest

from heurena_server.core import checkpack, packs

PACKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "problems")


def real_pack(name="gomoku") -> str:
    return os.path.join(PACKS, name)


class Scratch:
    """A writable copy of a pack, cleaned up by the test."""

    def __init__(self, source="gomoku"):
        self.dir = tempfile.mkdtemp(prefix="checkpack-")
        self.path = os.path.join(self.dir, "p")
        shutil.copytree(real_pack(source), self.path,
                        ignore=shutil.ignore_patterns("__pycache__"))

    def edit_judge(self, old: str, new: str, *, count: int = 1) -> None:
        path = os.path.join(self.path, "judge.py")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        assert source.count(old) >= 1, f"fixture text not found: {old!r}"
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(source.replace(old, new, count))

    def edit_meta(self, **changes) -> None:
        path = os.path.join(self.path, "meta.json")
        with open(path, encoding="utf-8") as f:
            meta = json.load(f)
        meta.update(changes)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(meta, f, ensure_ascii=False)

    def close(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


class CheckCase(unittest.TestCase):
    def setUp(self):
        self.scratch = Scratch()

    def tearDown(self):
        self.scratch.close()

    def report(self):
        return checkpack.check(self.scratch.path)

    def assert_error(self, report, fragment):
        self.assertTrue(
            any(fragment in message for message in report.errors),
            f"no error containing {fragment!r}; got {report.errors}")
        self.assertTrue(report.failed)

    def assert_no_error(self, report):
        self.assertFalse(report.failed, f"unexpected errors: {report.errors}")


class TestTheRealPacksPass(CheckCase):
    """Both shipped packs must be clean apart from documented warnings."""

    def test_gomoku_has_no_errors(self):
        self.assert_no_error(checkpack.check(real_pack("gomoku")))

    def test_gomoku_reverse_has_no_errors(self):
        self.assert_no_error(checkpack.check(real_pack("gomoku-reverse")))

    def test_a_dead_keyword_parameter_is_reported(self):
        """A `foul=` that no call passes is a field that stopped arriving.

        This was a real defect in the reverse pack: `outcome(foul=...)`
        existed, nothing passed it, and the shape only reached the outcome
        through `extra` -- so `data.foul`, which the renderer reads, was
        always missing. The check has to fire on a pack shaped like that.
        """
        self.scratch.edit_judge("foul=verdict,", "extra=verdict,")
        report = self.report()
        self.assertTrue(
            any("outcome()" in message and "foul" in message
                for message in report.warnings),
            f"the dead parameter was not reported: {report.warnings}")

    def test_the_shipped_packs_have_no_dead_parameters(self):
        """The complement: a pack that is correct must be quiet.

        A check that fires on correct code teaches the author to ignore the
        output, which is how the real defect above survived review.
        """
        for name in ("gomoku", "gomoku-reverse"):
            report = checkpack.check(real_pack(name))
            dead = [m for m in report.warnings if "no call" in m]
            self.assertFalse(dead, f"{name}: {dead}")


class TestBudgetArithmetic(CheckCase):
    def test_a_player_wall_clock_above_the_evaluation_is_an_error(self):
        self.scratch.edit_judge('"wallMs": 60_000', '"wallMs": 900_000')
        self.assert_error(self.report(), "a hung player cannot be caught")

    def test_a_memory_total_the_players_alone_exhaust_is_an_error(self):
        self.scratch.edit_meta(totalMemoryMb=400)
        self.assert_error(self.report(), "players alone can use")

    def test_a_tight_but_valid_budget_passes(self):
        # Two compiled players at 512 = 1024, plus the 64 MB judge allowance:
        # 1088 is the minimum, and the check requires strictly more than that.
        self.scratch.edit_meta(totalMemoryMb=1089)
        self.assert_no_error(self.report())

    def test_600_mb_is_no_longer_enough(self):
        """The same total that passed before M3: it fits two Python players
        and not two compiled ones, which is why the second check exists."""
        self.scratch.edit_meta(totalMemoryMb=600)
        self.assert_error(self.report(), "players can use")


class TestLanguageBudget(CheckCase):
    """M3: the sandbox raises a compiled player's `memMb`; this tool must see it.

    `checkpack` used to read only the pack's own `LIMITS.memMb` (the Python
    figure) and report ok while `languages.py` raised every C/C++ player to
    512. Two of those is 1024 MB, and `gomoku-reverse` declared 512 in total.
    """

    def test_a_pack_that_cannot_hold_two_compilers_is_an_error(self):
        """The exact reverse-pack bug: 512 total, two players at 512 each."""
        self.scratch.edit_meta(totalMemoryMb=512)
        report = self.report()
        self.assert_error(report, "cpp players can use 1024 MB")
        self.assertTrue(
            any("1088" in message for message in report.errors),
            f"the error should say the minimum is 1088: {report.errors}")

    def test_the_base_check_still_passes_at_that_total(self):
        """The old arithmetic alone did not catch it -- that is the whole bug.

        Built from `gomoku-reverse`, whose `LIMITS.memMb` is 128: 2 x 128 + 64
        fits in 512, so the base check says ok while two compiled players ask
        for 1024. (The `gomoku` fixture uses 256 per player, where 512 fails
        the base check too and the point would be lost.)
        """
        scratch = Scratch("gomoku-reverse")
        try:
            scratch.edit_meta(totalMemoryMb=512)
            report = checkpack.check(scratch.path)
            self.assertTrue(
                any("256 MB of players + judge fits in 512 MB" in message
                    for message in report.passed),
                f"the base check should still pass: {report.passed}")
            self.assert_error(report, "cpp players can use 1024 MB")
        finally:
            scratch.close()

    def test_a_declared_language_above_the_default_is_checked(self):
        """A pack may declare its own ceiling; the check uses the larger."""
        self.scratch.edit_meta(languageMemMb={"rust": 900})
        report = self.report()
        self.assert_error(report, "rust players can use")

    def test_a_language_below_the_base_is_not_double_reported(self):
        """A ceiling at or under `LIMITS.memMb` is already covered, and a
        second identical error trains the author to ignore the output."""
        self.scratch.edit_meta(languageMemMb={"python": 256})
        report = self.report()
        self.assertFalse(
            any("python players" in message for message in report.errors),
            f"python needs no separate check: {report.errors}")

    def test_both_shipped_packs_are_clean_at_1152(self):
        for name in ("gomoku", "gomoku-reverse"):
            report = checkpack.check(real_pack(name))
            self.assertFalse(
                any("players can use" in message for message in report.errors),
                f"{name} should fit two compiled players in its total: "
                f"{report.errors}")


class TestOutcomeContract(CheckCase):
    def test_a_judge_missing_the_tag_arrays_is_an_error(self):
        self.scratch.edit_judge('            "aTags": a_tags,\n', '')
        self.scratch.edit_judge('            "bTags": b_tags,\n', '')
        self.assert_error(self.report(), "aTags")

    def test_a_judge_missing_reason_is_an_error(self):
        """Every `reason` key is renamed, so the literal never appears.

        Renaming one occurrence would leave the others and the check would
        correctly stay quiet -- the field is still written somewhere.
        """
        path = os.path.join(self.scratch.path, "judge.py")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(source.replace('"reason":', '"why":'))
        self.assert_error(self.report(), "reason")


class TestViewerContract(CheckCase):
    def test_a_renderer_reading_a_key_nobody_writes_is_an_error(self):
        path = os.path.join(self.scratch.path, "view.js")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(source.replace("data.foul", "data.neverWritten"))
        self.assert_error(self.report(), "neverWritten")

    def test_a_field_added_by_subscript_counts_as_written(self):
        """`data["violator"] = ...` reaches the renderer; a check that only
        reads dict literals reports it as missing, which it did once."""
        report = checkpack.check(real_pack("gomoku"))
        self.assertFalse(
            any("violator" in message for message in report.errors),
            f"violator is written by subscript and must not be an error: "
            f"{report.errors}")


class TestEntryPoint(CheckCase):
    def test_the_idiomatic_main_guard_still_loads(self):
        """A judge written the normal Python way must be checkable.

        The loader used to cut the trailing `main()` string, which turns this
        form into an `if` with no body -- a SyntaxError pointing at the wrong
        line.
        """
        # The shipped file ends with a bare `main()` and no trailing newline.
        self.scratch.edit_judge(
            "\n\nmain()",
            '\n\nif __name__ == "__main__":\n    main()\n')
        report = self.report()
        self.assert_no_error(report)
        self.assertTrue(any("imports without running" in m
                            for m in report.passed), report.passed)


class TestLoadTimeFileChecks(unittest.TestCase):
    def test_a_binary_file_is_refused_at_load(self):
        scratch = Scratch()
        try:
            with open(os.path.join(scratch.path, "icon.png"), "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n")
            with self.assertRaises(packs.LoadError) as caught:
                packs.load_pack(scratch.path)
            self.assertIn("UTF-8", str(caught.exception))
        finally:
            scratch.close()

    def test_every_shipped_pack_is_utf8_text(self):
        """The rule the check above enforces, applied to what ships."""
        for name in os.listdir(PACKS):
            path = os.path.join(PACKS, name)
            if not os.path.isdir(path):
                continue
            packs.load_pack(path)        # raises if any file is not text


class TestExitCodes(unittest.TestCase):
    def test_a_clean_run_exits_zero(self):
        self.assertEqual(checkpack.main([real_pack("gomoku")]), 0)

    def test_a_failing_pack_exits_one(self):
        scratch = Scratch()
        try:
            scratch.edit_meta(totalMemoryMb=1)
            self.assertEqual(checkpack.main([scratch.path]), 1)
        finally:
            scratch.close()

    def test_a_missing_directory_is_reported_not_raised(self):
        self.assertEqual(checkpack.main(["/definitely/not/here"]), 1)


if __name__ == "__main__":
    unittest.main()