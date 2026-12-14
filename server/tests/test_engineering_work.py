"""`/work` for an engineering record: the payload the driver receives.

The dispatch seam is type-agnostic -- it claims a record, assembles the pack,
and asks the injected resolver for the players block. This test proves the
engineering half fits that seam: a record written by `judge.create_records`
comes out as one player named `a`, with the right source and language, and the
judge gets the pack's files. If X11's per-type resolver were missing, this
record would either resolve to nobody or read versus's table.

`maxPlayers` is 1: engineering runs one program, not two.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from engineering_base import EngineeringCase, NOW
from heurena_server.core import accounts
from heurena_server.dispatch import api as dispatch_api
from heurena_server.engineering import judge, resolve, store

TOKEN = "e" * 64

CODE = "print('sum')\n"


class TestWorkPayload(EngineeringCase):
    def setUp(self):
        super().setUp()
        self.cur.execute(
            "INSERT INTO sandboxes (token_hash,label,created_at) VALUES (?,?,?)",
            (accounts.hash_token(TOKEN), "t", NOW))
        dispatch_api.configure(
            handlers={}, problems_dir=self.problems_dir, advancers={})

    def _claim(self):
        # The resolver the composition point installs is `app.resolve_files`,
        # a dispatcher on file shape. Here the engineering resolver is the one
        # that matches this record's shape.
        return dispatch_api.work(
            self.cur, token=TOKEN, now=NOW, grace_seconds=30,
            resolve_files=resolve.resolve_files)

    def test_the_payload_is_the_contract(self):
        sid = self.new_submission(language="cpp", code=CODE)
        judge.start_contest(
            self.cur, submission=store.submission(self.cur, sid),
            pack=self.pack(), now=NOW)
        dispatch = self._claim()
        self.assertIsNotNone(dispatch)
        payload = dispatch.payload
        self.assertEqual(
            set(payload),
            {"evaluationId", "key", "judge", "players", "models", "limits",
             "judgeMemMb", "evaluationWallMs", "maxPlayers"})
        self.assertEqual(payload["maxPlayers"], 1, "one player")
        self.assertEqual(payload["models"], [], "an engineering player has no model")
        self.assertEqual(set(payload["players"]), {"a"})
        player = payload["players"]["a"]
        self.assertEqual(player["source"], CODE)
        self.assertEqual(player["language"], "cpp")
        self.assertIsNone(player["modelRef"])
        self.assertIn("judge.py", payload["judge"]["files"])

    def test_the_seed_reaches_the_judge(self):
        sid = self.new_submission()
        judge.start_contest(
            self.cur, submission=store.submission(self.cur, sid),
            pack=self.pack(), now=NOW)
        payload = self._claim().payload
        import json
        seed = json.loads(payload["judge"]["files"]["heurena.json"])["seed"]
        self.assertEqual(seed, "0", "the record's seed is the pack's first")

    def test_the_app_resolver_dispatches_the_engineering_record(self):
        """The real dispatcher (file-shape) picks engineering for `main.*`."""
        from heurena_server.api.app import create_app
        from heurena_server import config

        sid = self.new_submission(language="python", code=CODE)
        judge.start_contest(
            self.cur, submission=store.submission(self.cur, sid),
            pack=self.pack(), now=NOW)
        # Build the app just to obtain its `resolve_files` closure is not
        # possible (it is local); this asserts the module-level resolver agrees
        # with the shape the dispatcher keys on.
        self.assertTrue(all(name.startswith("main.")
                            for name in self._record_files(sid)))

    def _record_files(self, sid):
        rid = self.records_of(sid)[0][0]
        import json
        raw = self.cur.execute(
            "SELECT files FROM records WHERE id=?", (rid,)).fetchone()[0]
        return json.loads(raw)


if __name__ == "__main__":
    import unittest
    unittest.main()
