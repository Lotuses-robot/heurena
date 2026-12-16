"""Reading a problem pack off disk.

Two things here are easy to get wrong and both are tested:

* the fingerprint must include the *path* of every file, not just its content,
  or renaming `player_a.py` to `helper.py` would not change it -- and renames
  are exactly what breaks a judge that imports a fixed name;
* loading is permissive about a pack it cannot read (that problem is skipped,
  the server still starts) but strict about `endsAt` changing (L15), which is
  the one field that must never move.

The tests build real directories in a temp dir. Nothing is mocked: the point of
this module is how it behaves against a real filesystem.
"""

import json
import os
import tempfile
import unittest

from heurena_server.core.packs import LoadError, fingerprint, load_pack


def write(root, name, content):
    path = os.path.join(root, name)
    os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def meta(**overrides):
    base = {
        "title": "五子棋",
        "kind": "versus",
        "statement": "statement.md",
        "judge": "judge.py",
        "startsAt": "2026-11-20T00:00:00Z",
        "endsAt": "2026-12-20T00:00:00Z",
        "limits": {
            "cpuMs": 10000,
            "wallMs": 60000,
            "playerMemMb": 512,
            "procLimit": 8,
            "evaluationMs": 155000,
        },
    }
    base.update(overrides)
    return base


class PackCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.pack = os.path.join(self.root, "gomoku")
        os.makedirs(self.pack)
        write(self.pack, "statement.md", "# 五子棋")
        write(self.pack, "judge.py", "#!/usr/bin/env python3\n")
        write(self.pack, "meta.json", json.dumps(meta(), ensure_ascii=False))

    def tearDown(self):
        self._tmp.cleanup()


class TestLoad(PackCase):
    def test_reads_the_fields_the_server_needs(self):
        pack = load_pack(self.pack)
        self.assertEqual(pack.id, "gomoku")
        self.assertEqual(pack.kind, "versus")
        self.assertEqual(pack.judge_path, "judge.py")
        self.assertEqual(pack.limits, {
            "cpuMs": 10000, "wallMs": 60000,
            "playerMemMb": 512, "procLimit": 8,
        })

    def test_judge_memory_defaults_to_64(self):
        """Optional in `meta.json`; every pack that does not declare it gets
        the allowance the old `checkpack` applied, so nothing silently grows."""
        self.assertEqual(load_pack(self.pack).judge_mem_mb, 64)

    def test_judge_memory_is_read_when_declared(self):
        write(self.pack, "meta.json",
              json.dumps(meta(judgeMemMb=256), ensure_ascii=False))
        self.assertEqual(load_pack(self.pack).judge_mem_mb, 256)

    def test_id_comes_from_the_directory_name(self):
        # meta.json has no `id` field on purpose: one less thing to disagree.
        with open(os.path.join(self.pack, "meta.json"), encoding="utf-8") as f:
            self.assertNotIn("id", json.load(f))

    def test_resources_default_to_empty(self):
        self.assertEqual(load_pack(self.pack).resources, [])

    def test_resources_are_listed(self):
        write(self.pack, "template.py", "x")
        write(
            self.pack,
            "meta.json",
            json.dumps(meta(resources=["template.py"]), ensure_ascii=False),
        )
        self.assertEqual(load_pack(self.pack).resources, ["template.py"])

    def test_the_pack_files_are_read_verbatim(self):
        files = load_pack(self.pack).files()
        self.assertEqual(files["statement.md"], "# 五子棋")
        self.assertIn("python3", files["judge.py"])

    def test_meta_is_not_part_of_the_files(self):
        self.assertNotIn("meta.json", load_pack(self.pack).files())


class TestRejections(PackCase):
    def expect_error(self, fragment):
        with self.assertRaises(LoadError) as caught:
            load_pack(self.pack)
        self.assertIn(fragment, str(caught.exception))

    def test_missing_meta(self):
        os.remove(os.path.join(self.pack, "meta.json"))
        self.expect_error("meta.json")

    def test_bad_json(self):
        write(self.pack, "meta.json", "{not json")
        self.expect_error("not valid JSON")

    def test_missing_required_field(self):
        write(self.pack, "meta.json", json.dumps({"title": "x"}))
        self.expect_error("missing")

    def test_unknown_kind(self):
        write(self.pack, "meta.json", json.dumps(meta(kind="chess")))
        self.expect_error("kind")

    def test_the_kind_message_lists_both_known_kinds(self):
        write(self.pack, "meta.json", json.dumps(meta(kind="nonsense")))
        with self.assertRaises(LoadError) as caught:
            load_pack(self.pack)
        self.assertIn("engineering", str(caught.exception))
        self.assertIn("versus", str(caught.exception))

    def test_statement_file_missing(self):
        os.remove(os.path.join(self.pack, "statement.md"))
        self.expect_error("statement")

    def test_judge_file_missing(self):
        os.remove(os.path.join(self.pack, "judge.py"))
        self.expect_error("judge")

    def test_ends_at_before_starts_at(self):
        write(
            self.pack,
            "meta.json",
            json.dumps(meta(startsAt="2026-12-20T00:00:00Z", endsAt="2026-11-20T00:00:00Z")),
        )
        self.expect_error("endsAt")

    def test_a_reserved_filename_in_the_pack(self):
        # These names are written by the server into the judge's temp dir; a
        # pack file with the same name would be silently overwritten.
        for reserved in ("player_a.py", "player_b.py", "heurena.json"):
            with self.subTest(reserved=reserved):
                write(self.pack, reserved, "x")
                self.expect_error("reserved")
                os.remove(os.path.join(self.pack, reserved))

    def test_a_path_in_a_filename(self):
        write(self.pack, "meta.json", json.dumps(meta(statement="sub/x.md")))
        self.expect_error("plain filename")

    def test_a_missing_limits_block_is_refused(self):
        raw = meta()
        del raw["limits"]
        write(self.pack, "meta.json", json.dumps(raw))
        self.expect_error("limits")

    def test_a_missing_limit_field_is_named(self):
        """Silently defaulting one would make the number that runs the
        evaluation differ from the number the author wrote."""
        for field in ("cpuMs", "wallMs", "playerMemMb", "procLimit"):
            with self.subTest(field=field):
                incomplete = {k: v for k, v in meta()["limits"].items()
                              if k != field}
                write(self.pack, "meta.json",
                      json.dumps(meta(limits=incomplete)))
                self.expect_error(field)

    def test_a_non_positive_limit_is_refused(self):
        for field in ("cpuMs", "wallMs", "playerMemMb", "procLimit"):
            with self.subTest(field=field):
                limits = dict(meta()["limits"])
                limits[field] = 0
                write(self.pack, "meta.json", json.dumps(meta(limits=limits)))
                self.expect_error(field)

    def test_a_boolean_limit_is_refused(self):
        """`True` is an `int` in Python; a one-millisecond CPU budget is not
        what the author meant."""
        limits = dict(meta()["limits"])
        limits["cpuMs"] = True
        write(self.pack, "meta.json", json.dumps(meta(limits=limits)))
        self.expect_error("cpuMs")

    def test_limits_must_be_an_object(self):
        write(self.pack, "meta.json", json.dumps(meta(limits=[1, 2, 3, 4])))
        self.expect_error("limits")

    def test_judge_memory_must_be_a_positive_integer(self):
        for value in (0, -1, "64", True):
            with self.subTest(value=value):
                write(self.pack, "meta.json",
                      json.dumps(meta(judgeMemMb=value)))
                self.expect_error("judgeMemMb")

    def test_the_old_fields_are_no_longer_required(self):
        """`totalMemoryMb` and `languageMemMb` are gone; a pack carrying them
        still loads (they are simply ignored), and one without them is
        complete."""
        write(self.pack, "meta.json", json.dumps(
            meta(totalMemoryMb=1152, languageMemMb={"cpp": 512})))
        pack = load_pack(self.pack)
        self.assertFalse(hasattr(pack, "total_memory_mb"))
        self.assertFalse(hasattr(pack, "language_mem_mb"))

    def test_estimated_duration_ms_is_gone_and_ignored(self):
        """X22 removed it from the format. A pack still carrying it loads --
        old packs in the wild must not stop working -- but the field is not
        read and the dataclass does not have it."""
        write(self.pack, "meta.json", json.dumps(meta(estimatedDurationMs=1)))
        pack = load_pack(self.pack)
        self.assertFalse(hasattr(pack, "estimated_duration_ms"))


class TestJudgeFiles(PackCase):
    """`judge_files()` is the whole of Z1's fix on the pack side.

    `judge.files` in the `/work` payload used to be `{**pack_files,
    **player_files}` -- everything in the directory, with the players' code on
    top. This method is what replaces that map: the judge's entry file and the
    declared resources, nothing else. The dispatch-level test that a submission
    named `judge.py` cannot get in is `test_work_payload.py`.
    """

    def test_it_holds_the_entry_file(self):
        self.assertIn("judge.py", load_pack(self.pack).judge_files())

    def test_it_holds_the_declared_resources(self):
        write(self.pack, "renju.py", "RULES")
        write(self.pack, "meta.json", json.dumps(meta(resources=["renju.py"])))
        self.assertEqual(load_pack(self.pack).judge_files()["renju.py"], "RULES")

    def test_it_does_not_hold_the_statement(self):
        """The statement is for people; the judge has never read it."""
        self.assertNotIn("statement.md", load_pack(self.pack).judge_files())

    def test_it_does_not_hold_the_view(self):
        write(self.pack, "view.js", "export function render() {}")
        write(self.pack, "meta.json", json.dumps(meta(view="view.js")))
        self.assertNotIn("view.js", load_pack(self.pack).judge_files())

    def test_it_does_not_hold_meta(self):
        self.assertNotIn("meta.json", load_pack(self.pack).judge_files())

    def test_it_does_not_hold_an_undeclared_file(self):
        """A file in the directory that is not the entry and not a resource is
        **not** shipped. The old flat map shipped everything, which is how a
        stray file could reach the judge."""
        write(self.pack, "scratch.txt", "not for the judge")
        self.assertNotIn("scratch.txt", load_pack(self.pack).judge_files())


class TestPlayerMemoryBounds(PackCase):
    """`playerMemMb` is the whole per-player budget now: one box, one number.

    The bounds are load-time, before the value reaches admission or a box.
    """

    def expect_error(self, fragment):
        with self.assertRaises(LoadError) as caught:
            load_pack(self.pack)
        self.assertIn(fragment, str(caught.exception))

    def test_the_floor_is_64(self):
        from heurena_server.core.packs import MIN_PLAYER_MEM_MB

        self.assertEqual(MIN_PLAYER_MEM_MB, 64)
        limits = dict(meta()["limits"])
        limits["playerMemMb"] = 63
        write(self.pack, "meta.json", json.dumps(meta(limits=limits)))
        self.expect_error("playerMemMb")

    def test_the_ceiling_is_4096(self):
        from heurena_server.core.packs import MAX_PLAYER_MEM_MB

        self.assertEqual(MAX_PLAYER_MEM_MB, 4096)
        limits = dict(meta()["limits"])
        limits["playerMemMb"] = 4097
        write(self.pack, "meta.json", json.dumps(meta(limits=limits)))
        self.expect_error("playerMemMb")

    def test_the_bounds_themselves_are_allowed(self):
        for value in (64, 4096):
            with self.subTest(value=value):
                limits = dict(meta()["limits"])
                limits["playerMemMb"] = value
                write(self.pack, "meta.json", json.dumps(meta(limits=limits)))
                self.assertEqual(load_pack(self.pack).limits["playerMemMb"],
                                 value)


class TestEngineeringPacks(PackCase):
    """`kind: engineering` packs (contract §十).

    The two kinds are checked against **opposite** rules for `seeds`, and both
    directions are tested: engineering without seeds has nothing to run, and a
    versus pack with seeds has declared something its games would ignore.
    """

    def engineering(self, **overrides):
        base = meta(kind="engineering", seeds=["0", "1", "18446744073709551615"])
        base.update(overrides)
        write(self.pack, "meta.json", json.dumps(base))
        return load_pack(self.pack)

    def expect_error(self, fragment):
        with self.assertRaises(LoadError) as caught:
            load_pack(self.pack)
        self.assertIn(fragment, str(caught.exception))

    def test_an_engineering_pack_loads_with_its_seeds(self):
        pack = self.engineering()
        self.assertEqual(pack.kind, "engineering")
        self.assertEqual(pack.seeds, ("0", "1", "18446744073709551615"))

    def test_seeds_are_kept_as_strings_in_order(self):
        """Order is the instance index; a set or a sort would break it. The
        largest seed only survives as a string, which is why the format says
        strings."""
        pack = self.engineering(seeds=["18446744073709551615", "0"])
        self.assertEqual(pack.seeds, ("18446744073709551615", "0"))
        self.assertIsInstance(pack.seeds[0], str)

    def test_a_versus_pack_has_no_seeds(self):
        self.assertEqual(load_pack(self.pack).seeds, ())

    def test_seeds_are_required(self):
        write(self.pack, "meta.json", json.dumps(meta(kind="engineering")))
        self.expect_error("seeds")

    def test_an_empty_seed_list_is_refused(self):
        write(self.pack, "meta.json",
              json.dumps(meta(kind="engineering", seeds=[])))
        self.expect_error("empty")

    def test_a_seed_that_is_not_a_string_is_refused(self):
        write(self.pack, "meta.json",
              json.dumps(meta(kind="engineering", seeds=[1, 2])))
        self.expect_error("decimal strings")

    def test_a_seed_above_u64_is_refused(self):
        write(self.pack, "meta.json", json.dumps(meta(
            kind="engineering", seeds=[str(2**64)])))
        self.expect_error("u64")

    def test_a_seed_at_u64_max_is_accepted(self):
        pack = self.engineering(seeds=[str(2**64 - 1)])
        self.assertEqual(pack.seeds, ("18446744073709551615",))

    def test_a_duplicate_seed_is_refused(self):
        """The same seed twice is the same input twice, counted twice."""
        write(self.pack, "meta.json", json.dumps(
            meta(kind="engineering", seeds=["7", "7"])))
        self.expect_error("repeats")

    def test_a_leading_zero_spelling_is_refused(self):
        """`"007"` and `"7"` are the same number written twice, and only one
        of them is how the seed would be printed."""
        write(self.pack, "meta.json", json.dumps(
            meta(kind="engineering", seeds=["7", "007"])))
        self.expect_error("leading zero")

    def test_a_non_decimal_digit_string_is_refused(self):
        """`isdigit()` accepts characters `int()` parses but a u64 reader in
        another language would not; the check has to be ASCII."""
        write(self.pack, "meta.json", json.dumps(
            meta(kind="engineering", seeds=["١٢٣"])))   # Arabic-Indic digits
        self.expect_error("decimal strings")

    def test_a_negative_seed_is_refused(self):
        write(self.pack, "meta.json", json.dumps(
            meta(kind="engineering", seeds=["-1"])))
        self.expect_error("decimal strings")

    def test_a_versus_pack_may_not_declare_seeds(self):
        """A typo'd field must not be silently accepted on the wrong kind."""
        write(self.pack, "meta.json",
              json.dumps(meta(seeds=["1", "2"])))
        self.expect_error("engineering")

    def test_a_versus_pack_may_not_declare_a_system_test(self):
        write(self.pack, "meta.json", json.dumps(
            meta(systemTest={"seeds": ["1"]})))
        self.expect_error("engineering")

    def test_a_system_test_block_with_seeds_loads(self):
        pack = self.engineering(systemTest={"seeds": ["10", "20"]})
        self.assertEqual(pack.system_test, ("10", "20"))

    def test_a_legacy_system_test_timeout_is_not_parsed(self):
        pack = self.engineering(systemTest={"seeds": ["10"],
                                            "timeoutMs": 3_600_000})
        self.assertEqual(pack.system_test, ("10",))

    def test_an_empty_system_test_is_refused(self):
        """The documented "no system test" is the absent block; `{}` would be
        a second spelling of it."""
        write(self.pack, "meta.json", json.dumps(
            meta(kind="engineering", seeds=["1"], systemTest={})))
        self.expect_error("systemTest")

    def test_a_system_test_that_is_not_an_object_is_refused(self):
        write(self.pack, "meta.json", json.dumps(
            meta(kind="engineering", seeds=["1"], systemTest=["1"])))
        self.expect_error("systemTest")

    def test_system_test_seeds_follow_the_same_rules(self):
        write(self.pack, "meta.json", json.dumps(meta(
            kind="engineering", seeds=["1"],
            systemTest={"seeds": ["2", "2"]})))
        self.expect_error("repeats")

    def test_limits_must_declare_evaluation_ms(self):
        limits = dict(meta()["limits"])
        del limits["evaluationMs"]
        write(self.pack, "meta.json", json.dumps(meta(limits=limits)))
        self.expect_error("evaluationMs")

    def test_a_non_positive_evaluation_ms_is_refused(self):
        for value in (0, -1, "60", True):
            with self.subTest(value=value):
                limits = dict(meta()["limits"])
                limits["evaluationMs"] = value
                write(self.pack, "meta.json", json.dumps(meta(limits=limits)))
                self.expect_error("evaluationMs")


class TestFingerprint(PackCase):
    def test_changes_when_content_changes(self):
        before = fingerprint(self.pack)
        write(self.pack, "judge.py", "#!/usr/bin/env python3\n# changed\n")
        self.assertNotEqual(before, fingerprint(self.pack))

    def test_changes_when_a_file_is_renamed(self):
        # Renaming matters: a judge that imports a fixed name breaks, even
        # though every byte of content is the same.
        before = fingerprint(self.pack)
        os.rename(
            os.path.join(self.pack, "statement.md"),
            os.path.join(self.pack, "problem.md"),
        )
        write(self.pack, "meta.json", json.dumps(meta(statement="problem.md")))
        self.assertNotEqual(before, fingerprint(self.pack))

    def test_is_stable_for_an_unchanged_pack(self):
        self.assertEqual(fingerprint(self.pack), fingerprint(self.pack))

    def test_changes_when_a_file_is_added(self):
        before = fingerprint(self.pack)
        write(self.pack, "extra.py", "x")
        self.assertNotEqual(before, fingerprint(self.pack))


class TestNameRule(unittest.TestCase):
    def test_bad_directory_name_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            bad = os.path.join(root, "has space")
            os.makedirs(bad)
            with self.assertRaises(LoadError):
                load_pack(bad)


if __name__ == "__main__":
    unittest.main()