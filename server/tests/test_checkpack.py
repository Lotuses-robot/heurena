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


class EngineeringScratch:
    """A minimal engineering pack, written from scratch.

    **Not a copy of gomoku.** An engineering pack has no sides, no `view.js`
    and no `_tags(result, black)`; building one out of the versus fixture would
    mean stripping four files and hand-editing a judge, and every deletion is a
    place this fixture could stop being an engineering pack without anyone
    noticing.

    The judge is deliberately plain: it defines `main`, puts the three fields
    of contract §九 in a dict, and does nothing else. That is the smallest judge
    whose outcome contract passes, which is what makes the tests about *pack*
    validation instead of about the judge.
    """

    JUDGE = '''\
import json


def main():
    outcome = {"score": 0, "reason": "ok", "tags": []}
    print(json.dumps(outcome))


main()
'''

    def __init__(self, **overrides):
        self.dir = tempfile.mkdtemp(prefix="checkpack-eng-")
        self.path = os.path.join(self.dir, "eng")
        os.makedirs(self.path)
        with open(os.path.join(self.path, "judge.py"), "w",
                  encoding="utf-8", newline="\n") as f:
            f.write(self.JUDGE)
        with open(os.path.join(self.path, "statement.md"), "w",
                  encoding="utf-8", newline="\n") as f:
            f.write("# 工程题\n")
        meta = {
            "title": "工程题",
            "kind": "engineering",
            "statement": "statement.md",
            "judge": "judge.py",
            "startsAt": "2026-01-01T00:00:00Z",
            "endsAt": "2027-01-01T00:00:00Z",
            "limits": {"cpuMs": 2000, "wallMs": 8000,
                       "playerMemMb": 1024, "procLimit": 4},
            "seeds": ["0", "18446744073709551615"],
        }
        meta.update(overrides)
        self.write_meta(meta)

    def write_meta(self, meta) -> None:
        with open(os.path.join(self.path, "meta.json"), "w",
                  encoding="utf-8", newline="\n") as f:
            json.dump(meta, f, ensure_ascii=False)

    def meta(self) -> dict:
        with open(os.path.join(self.path, "meta.json"), encoding="utf-8") as f:
            return json.load(f)

    def close(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


class Scratch:
    """A writable copy of a pack, cleaned up by the test.

    **The copy is brought to the current `meta.json` format on the way in.**
    The shipped packs are rewritten by a different team (D), and until they
    land every copy would fail at load with `limits is missing` -- which would
    make every check below report the same unrelated error and prove nothing
    about the check it names. Normalising here keeps these tests about the
    checker; `TestTheRealPacksPass` is the one that is *supposed* to fail while
    the packs are stale, and it reads the real directory directly.
    """

    def __init__(self, source="gomoku"):
        self.dir = tempfile.mkdtemp(prefix="checkpack-")
        self.path = os.path.join(self.dir, "p")
        shutil.copytree(real_pack(source), self.path,
                        ignore=shutil.ignore_patterns("__pycache__"))
        self._normalise_meta()

    def _normalise_meta(self) -> None:
        path = os.path.join(self.path, "meta.json")
        with open(path, encoding="utf-8") as f:
            meta = json.load(f)
        meta.pop("totalMemoryMb", None)
        meta.pop("languageMemMb", None)
        meta.setdefault("limits", {"cpuMs": 10000, "wallMs": 60000,
                                   "playerMemMb": 512, "procLimit": 8})
        meta.setdefault("judgeMemMb", 64)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(meta, f, ensure_ascii=False)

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
    """The clocks. Memory no longer has a cross-field check: each player has
    its own box with its own limit, so the fields do not have to add up.

    `evaluationWallMs` is **derived** (`packs.evaluation_wall_ms`) rather than
    declared, which is what makes the contract's `> 2 x wallMs` rule always
    true by construction. `checkpack` asserts the derivation still holds --
    a `packs` change that dropped the reporting term would otherwise ship
    silently, and every hung player would take the evaluation down.
    """

    def test_a_valid_pack_reports_the_hung_player_is_caught(self):
        report = self.report()
        self.assertTrue(
            any("hung player is caught" in message
                for message in report.passed),
            f"the clock check should pass: {report.passed}")

    def test_the_reported_evaluation_clock_is_strictly_above_the_rule(self):
        """The published number has to satisfy the contract's `>` rule."""
        limits = {"cpuMs": 10000, "wallMs": 60000,
                  "playerMemMb": 512, "procLimit": 8}
        wall = packs.evaluation_wall_ms(limits)
        self.assertGreater(wall, packs.EVALUATION_WALL_MULTIPLE * 60000)

    def test_a_broken_derivation_is_an_error(self):
        """If `evaluation_wall_ms` stopped adding the reporting term, the
        derivation would be exactly `2 x wallMs` -- not `>`, and the failure
        must be loud rather than shipping as a wall-kill."""
        from heurena_server.core import packs as packs_module

        original = packs_module.evaluation_wall_ms
        packs_module.evaluation_wall_ms = lambda limits: (
            packs_module.EVALUATION_WALL_MULTIPLE * limits["wallMs"])
        try:
            report = self.report()
            self.assert_error(report, "not above")
        finally:
            packs_module.evaluation_wall_ms = original

    def test_a_wall_clock_less_than_a_quarter_of_cpu_is_warned_about(self):
        self.scratch.edit_meta(limits={"cpuMs": 60000, "wallMs": 20000,
                                       "playerMemMb": 512, "procLimit": 8})
        report = self.report()
        self.assertFalse(report.failed, report.errors)
        self.assertTrue(
            any("4x limits.cpuMs" in message for message in report.warnings),
            report.warnings)


class TestJudgeLimitsConstant(CheckCase):
    """The judge's `LIMITS` is dead now; `--check-pack` says so.

    Contract §三: the numbers live in `meta.json` once. Two cases, and both
    matter:

    * **A migrated pack** must produce no `LIMITS` warning. That is the real
      packs today, and a warning on them would be a false alarm telling an
      author to delete something already deleted.
    * **A pack still carrying the constant** gets a warning, not an error --
      during migration a pack that still works should not be refused.

    The stale case is built from the fixture rather than from a real pack, so
    this keeps testing the checker after the last real pack has migrated.
    """

    def test_the_real_packs_do_not_carry_a_stale_limits(self):
        """Both shipped packs have migrated; neither may warn."""
        for pack in ("gomoku", "gomoku-reverse"):
            report = checkpack.check(real_pack(pack))
            self.assertFalse(report.failed, report.errors)
            stale = [m for m in report.warnings if "LIMITS" in m]
            self.assertEqual(
                stale, [],
                f"{pack} still warns about a stale LIMITS, but the constant "
                f"is gone: {stale}")

    def test_a_judge_that_still_has_limits_is_warned_about(self):
        """The migration path: an un-migrated pack warns but still passes."""
        self.scratch.edit_judge(
            "def main():", "LIMITS = {'cpuMs': 1000}\n\n\ndef main():")
        report = self.report()
        self.assertFalse(report.failed, report.errors)
        self.assertTrue(
            any("LIMITS" in message for message in report.warnings),
            f"a stale LIMITS should be warned about: {report.warnings}")

    def test_a_disagreement_names_the_differing_field(self):
        """The warning must say which number is stale, or the author cannot
        tell what to delete."""
        self.scratch.edit_judge(
            "def main():",
            "LIMITS = {'cpuMs': 1000, 'memMb': 128}\n\n\ndef main():")
        report = self.report()
        warnings = [m for m in report.warnings if "disagrees" in m]
        self.assertTrue(warnings, report.warnings)
        self.assertTrue(any("playerMemMb" in m or "wallMs" in m
                            for m in warnings), warnings)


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


class TestEngineeringPacksAreCheckedByTheirOwnContract(unittest.TestCase):
    """`--check-pack` must not judge an engineering pack by versus's rules.

    Two of the checks were versus knowledge written as code:

    * `OUTCOME_FIELDS` -- four names (`result`/`aTags`/`bTags`), which an
      engineering judge answering `score`/`reason`/`tags` (contract §九) never
      writes. The research document named this the false error that makes an
      author ignore the tool.
    * `_check_tags` -- calls `judge._tags(result, black)` with `"a"`/`"b"`,
      which an engineering judge has no reason to define.

    The pack-format checks that *do* apply to every kind (it loads, the entry
    point, the clock arithmetic, the renderer) must still run, so a valid
    engineering pack is silent and a broken one is still caught.
    """

    def setUp(self):
        self.scratch = EngineeringScratch()

    def tearDown(self):
        self.scratch.close()

    def test_a_valid_engineering_pack_has_no_errors(self):
        report = checkpack.check(self.scratch.path)
        self.assertEqual(report.errors, [], report.errors)

    def test_its_score_reason_tags_outcome_is_not_an_error(self):
        """The exact false error: versus's four names reported as missing."""
        report = checkpack.check(self.scratch.path)
        self.assertFalse(
            any("aTags" in message or "bTags" in message
                for message in report.errors),
            f"an engineering judge was judged by versus's fields: "
            f"{report.errors}")

    def test_it_does_not_complain_about_a_missing_tags_function(self):
        """`_tags(result, black)` is versus's signature; an engineering judge
        without one is correct, not incomplete."""
        report = checkpack.check(self.scratch.path)
        self.assertFalse(
            any("_tags" in message
                for message in report.warnings + report.errors),
            f"engineering pack warned about versus's tag hook: "
            f"{report.warnings} {report.errors}")

    def test_the_shared_checks_still_run(self):
        """The clock arithmetic applies to every kind, and skipping the
        versus-only checks must not have skipped this one."""
        report = checkpack.check(self.scratch.path)
        self.assertTrue(
            any("hung player is caught" in message for message in report.passed),
            report.passed)

    def test_a_broken_budget_is_still_an_error(self):
        meta = self.scratch.meta()
        meta["limits"]["wallMs"] = 0
        self.scratch.write_meta(meta)
        report = checkpack.check(self.scratch.path)
        self.assertTrue(report.failed, report.errors)

    def test_a_missing_seed_list_fails_at_load(self):
        meta = self.scratch.meta()
        del meta["seeds"]
        self.scratch.write_meta(meta)
        report = checkpack.check(self.scratch.path)
        self.assertTrue(
            any("seeds" in message for message in report.errors), report.errors)

    def test_a_duplicate_system_test_seed_fails_at_load(self):
        meta = self.scratch.meta()
        meta["systemTest"] = {"seeds": ["5", "5"]}
        self.scratch.write_meta(meta)
        report = checkpack.check(self.scratch.path)
        self.assertTrue(
            any("repeats" in message for message in report.errors), report.errors)

    def test_a_seed_above_u64_fails_at_load(self):
        meta = self.scratch.meta()
        meta["seeds"] = [str(2**64)]
        self.scratch.write_meta(meta)
        report = checkpack.check(self.scratch.path)
        self.assertTrue(
            any("u64" in message for message in report.errors), report.errors)

    def test_a_versus_pack_with_a_system_test_fails_at_load(self):
        """The mirror image, through the same entry point: gomoku plus a field
        that only engineering may have."""
        scratch = Scratch()
        try:
            scratch.edit_meta(systemTest={"seeds": ["1"]})
            report = checkpack.check(scratch.path)
            self.assertTrue(
                any("engineering" in message for message in report.errors),
                report.errors)
        finally:
            scratch.close()

    def test_the_exit_code_is_zero_for_a_valid_engineering_pack(self):
        self.assertEqual(checkpack.main([self.scratch.path]), 0)


class TestExitCodes(unittest.TestCase):
    def test_a_clean_run_exits_zero(self):
        self.assertEqual(checkpack.main([real_pack("gomoku")]), 0)

    def test_a_failing_pack_exits_one(self):
        scratch = Scratch()
        try:
            scratch.edit_meta(limits={"cpuMs": 0, "wallMs": 60000,
                                      "playerMemMb": 512, "procLimit": 8})
            self.assertEqual(checkpack.main([scratch.path]), 1)
        finally:
            scratch.close()

    def test_a_missing_directory_is_reported_not_raised(self):
        self.assertEqual(checkpack.main(["/definitely/not/here"]), 1)


if __name__ == "__main__":
    unittest.main()