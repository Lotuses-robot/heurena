"""What the statement promises a player must actually be true.

A statement is documentation, and documentation drifts. The two worst
drifts are the ones that cost a player their contest:

* the statement says a module may be imported, and the judge's sandbox setup
  makes that import fail -- `ModuleNotFoundError` during import is reported as
  `forfeit:died`, `_refine` turns that into `a_violation`, and the submission
  is frozen (L22/L25). Measured 2026-11-25 on both packs: the statement said
  `import renju` and `-I` removed the script's directory from `sys.path`.

These tests run the *real* player environment the judge builds -- the same
file set, the same interpreter flags -- against the statement's own claims.
They are the link between `statement.md` and `judge.py` that nothing else
enforces.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import judge_loader  # noqa: E402

PACKS = ("gomoku", "gomoku-reverse")

#: A program that does what the statement tells it to: import the rule module
#: and use it.
IMPORT_PROGRAM = """\
import renju

board = renju.new_board(15)
print("ok", renju.BLACK)
"""


def load(pack):
    return judge_loader.load_judge(pack=pack, name=f"spawn_{pack.replace('-', '_')}")


def player_files(pack, judge):
    """The exact files the judge hands a player, plus `main.py`."""
    root = judge_loader.pack_dir(pack)
    files = {}
    for name in judge.PLAYER_RESOURCES:
        with open(os.path.join(root, name), encoding="utf-8") as f:
            files[name] = f.read()
    return files


def run_player(files, command, source):
    with tempfile.TemporaryDirectory() as directory:
        with open(os.path.join(directory, "main.py"), "w", encoding="utf-8") as f:
            f.write(source)
        for name, content in files.items():
            with open(os.path.join(directory, name), "w", encoding="utf-8") as f:
                f.write(content)
        return subprocess.run(
            command, cwd=directory, capture_output=True, text=True, timeout=30)


class TestTheImportClaimHolds(unittest.TestCase):
    """`statement.md` says `renju.py` can be imported. Prove it, per pack."""

    def test_the_statement_still_makes_the_claim(self):
        """If someone deletes the promise, this suite should notice rather
        than keep testing a sentence nobody says."""
        for pack in PACKS:
            statement = os.path.join(judge_loader.pack_dir(pack), "statement.md")
            with open(statement, encoding="utf-8") as f:
                text = f.read()
            self.assertIn("可以 import", text,
                          f"{pack}'s statement no longer offers the import; "
                          f"either restore it or drop PLAYER_RESOURCES")

    def test_the_judge_ships_the_rule_module(self):
        for pack in PACKS:
            judge = load(pack)
            self.assertIn("renju.py", judge.PLAYER_RESOURCES,
                          f"{pack} does not forward renju.py to its players")

    def test_a_player_that_imports_it_succeeds(self):
        import judge_loader
        table = judge_loader.languages()
        # The command the sandbox actually runs, with this interpreter
        # substituted for `python3` so the test does not depend on PATH.
        command = [sys.executable] + table.LANGUAGES["python"].command()[1:]
        for pack in PACKS:
            judge = load(pack)
            files = player_files(pack, judge)
            result = run_player(files, command, IMPORT_PROGRAM)
            self.assertEqual(
                result.returncode, 0,
                f"{pack}: a player following the statement failed:\n"
                f"{result.stderr}")
            self.assertIn("ok", result.stdout)


class TestTheInterpreterFlagsAreTheReason(unittest.TestCase):
    """The flags matter, and this is why the judge does not use `-I`.

    Keeping the failing case as a test means a future "tighten the sandbox"
    change to `-I` fails here, with the explanation attached, instead of
    silently re-breaking the statement's promise.
    """

    def test_dash_I_would_break_the_import(self):
        judge = load("gomoku")
        files = player_files("gomoku", judge)
        result = run_player(
            files, [sys.executable, "-u", "-I", "main.py"], IMPORT_PROGRAM)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No module named", result.stderr)

    def test_the_judge_does_not_use_dash_I(self):
        """The command now comes from the shared language table, so that is
        where the flags live. The judge is checked only for not hard-coding
        its own -- one table, one place for the reason to be written down.
        """
        import judge_loader
        table = judge_loader.languages()

        python = table.LANGUAGES["python"]
        flags = python.command()
        self.assertNotIn("-I", flags,
                         "the python command uses -I, which breaks the "
                         "statement's import promise")
        self.assertIn("-E", flags, "should still ignore env vars")
        # `-s` (lowercase) skips only the user site directory; `-S` skipped
        # every site directory, which made numpy and every other third-party
        # library unreachable (M2).
        self.assertIn("-s", flags, "should still skip the user site directory")
        self.assertNotIn("-S", flags,
                         "the python command uses -S, which drops system "
                         "site-packages and makes `import numpy` impossible")

    def test_no_judge_hard_codes_its_own_command(self):
        """The judge must ask the table, not spell a command itself.

        `python3` in the shebang and in prose is fine; what must be gone is a
        `command=` list containing an interpreter, because that is the thing
        that used to make a judge single-language.
        """
        for pack in PACKS:
            judge_path = os.path.join(judge_loader.pack_dir(pack), "judge.py")
            with open(judge_path, encoding="utf-8") as f:
                source = f.read()
            spawn = re.search(r"command=\[(.*?)\]", source, re.S)
            self.assertIsNone(
                spawn,
                f"{pack} spells out a command={spawn.group(0) if spawn else ''}; "
                f"the command belongs in the shared language table")
            self.assertIn("lang.command()", source,
                          f"{pack} does not ask the language table for a command")


if __name__ == "__main__":
    unittest.main()