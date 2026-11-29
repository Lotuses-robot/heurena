"""The record -> `/work` players resolver (X11).

The record stores a reference, not the code; this is where it is read back.
`main.<ext>` in, `{"a": {source, language, modelId}}` out.

The one property worth a test of its own: the engineering resolver must not
read versus's `submissions`, and the versus resolver must not read
`engineering_submissions`. They are different tables keyed by different id
spaces; a shared resolver (X11's bug) would read somebody else's program.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from engineering_base import EngineeringCase, NOW
from heurena_server.engineering import resolve, store


class TestResolve(EngineeringCase):
    def test_a_reference_becomes_a_players_block(self):
        sid = self.new_submission(language="cpp", code="int main(){}\n")
        files = {"main.cpp": {"submissionId": sid}}
        players = resolve.resolve_files(self.cur, files)
        self.assertEqual(set(players), {"a"}, "one player, side a")
        self.assertEqual(players["a"]["language"], "cpp")
        self.assertEqual(players["a"]["source"], "int main(){}\n")
        self.assertIsNone(players["a"]["modelId"],
                          "engineering has no model channel (X10)")

    def test_a_literal_file_passes_through(self):
        """A test record that stores the source directly still resolves."""
        players = resolve.resolve_files(
            self.cur, {"main.py": "print(1)\n"})
        self.assertEqual(players["a"]["source"], "print(1)\n")
        self.assertEqual(players["a"]["language"], "python")

    def test_a_versus_filename_is_ignored(self):
        """`player_a.py` is not engineering's file; it must not resolve."""
        players = resolve.resolve_files(
            self.cur, {"player_a.py": {"submissionId": 1}})
        self.assertEqual(players, {}, "no main file, no player")

    def test_a_missing_submission_raises(self):
        with self.assertRaises(KeyError):
            resolve.resolve_files(
                self.cur, {"main.py": {"submissionId": 9999}})

    def test_it_reads_engineering_submissions_not_versus(self):
        """X11: the resolver reads this type's table and only this type's."""
        sid = self.new_submission(language="python", code="mine\n")
        # A versus submission with the same id in the other table must not
        # shadow it. Inserting one at the same id proves which table is read.
        self.cur.execute(
            "INSERT INTO submissions (id,user_id,problem_id,code,submitted_at)"
            " VALUES (?,?,?,?,?)",
            (sid, self.alice, self.problem_id, "theirs\n", NOW))
        players = resolve.resolve_files(
            self.cur, {"main.py": {"submissionId": sid}})
        self.assertEqual(players["a"]["source"], "mine\n")


class TestInputChannel(EngineeringCase):
    """The player's input comes from stdin, not from a file (X51).

    History, because it went both ways. The first version declared
    `heurena.json` in the player's `resources` so the solution could `open()`
    it; that was needed, because the sandbox had no way to signal end of
    input. Once `close_stdin` existed the file became the wrong shape: AHC
    problems read stdin, and a submission written against a Heurena-only
    filename has to be rewritten for any real contest.
    """

    def test_the_player_is_not_handed_the_seed_file(self):
        sid = self.new_submission(language="python", code="print(1)\n")
        players = resolve.resolve_files(
            self.cur, {"main.py": {"submissionId": sid}})
        self.assertNotIn("resources", players["a"],
                         "the seed file stays the judge's; input goes on stdin")

    def test_the_judge_still_gets_the_seed(self):
        """`heurena.json` is written into the judge's directory, and stays there.

        The judge needs the seed to know what to expect. It is the *player*
        that no longer sees the file.
        """
        import inspect

        from heurena_server.dispatch import api as dispatch_api

        source = inspect.getsource(dispatch_api)
        self.assertIn(f'"{resolve.SEED_FILE}"', source,
                      "dispatch still writes heurena.json for the judge")
        self.assertEqual(resolve.SEED_FILE, "heurena.json")


if __name__ == "__main__":
    import unittest
    unittest.main()
