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
        "estimatedDurationMs": 60000,
        "totalMemoryMb": 512,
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
        self.assertEqual(pack.estimated_duration_ms, 60000)
        self.assertEqual(pack.total_memory_mb, 512)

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

    def test_non_positive_budgets(self):
        for field in ("estimatedDurationMs", "totalMemoryMb"):
            with self.subTest(field=field):
                write(self.pack, "meta.json", json.dumps(meta(**{field: 0})))
                self.expect_error(field)


class TestLanguageMemMb(PackCase):
    """`languageMemMb` is optional, and absent means "use the built-in default".

    M3: `--check-pack` could not see the sandbox raising a compiled player's
    `memMb`, so a pack whose total was too small for two compilers passed.
    The pack declares the raised figure here; a pack that does not declare it
    still gets checked, against `checkpack.DEFAULT_LANGUAGE_MEM_MB`.
    """

    def test_defaults_to_empty(self):
        self.assertEqual(load_pack(self.pack).language_mem_mb, {})

    def test_reads_the_declared_figures(self):
        write(self.pack, "meta.json", json.dumps(
            meta(languageMemMb={"cpp": 512, "c": 512}), ensure_ascii=False))
        self.assertEqual(load_pack(self.pack).language_mem_mb,
                         {"cpp": 512, "c": 512})

    def test_a_non_object_is_refused(self):
        write(self.pack, "meta.json", json.dumps(meta(languageMemMb=[512])))
        with self.assertRaises(LoadError) as caught:
            load_pack(self.pack)
        self.assertIn("languageMemMb", str(caught.exception))

    def test_a_non_positive_value_is_refused(self):
        for value in (0, -1, "512", None, True):
            with self.subTest(value=value):
                write(self.pack, "meta.json", json.dumps(
                    meta(languageMemMb={"cpp": value})))
                with self.assertRaises(LoadError) as caught:
                    load_pack(self.pack)
                self.assertIn("positive integer", str(caught.exception))

    def test_the_shipped_packs_declare_the_sandbox_ceiling(self):
        """Both packs must declare what `languages.py` actually applies, or
        the budget check runs on a number the sandbox will not use."""
        packs_dir = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "problems")
        for name in ("gomoku", "gomoku-reverse"):
            pack = load_pack(os.path.join(packs_dir, name))
            self.assertEqual(pack.language_mem_mb, {"cpp": 512, "c": 512},
                             f"{name} must declare the compiled ceilings")
            self.assertGreaterEqual(pack.total_memory_mb, 2 * 512 + 64,
                                    f"{name} must fit two compiled players")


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