"""ok:false covers two unrelated situations that must not be conflated.

The sandbox says ok:false both when it declines to start a task and when a task
it ran has failed. The first means "nothing happened, offer it elsewhere"; the
second means "this game is over, here is why". Treating both as a refusal made
a wall-killed evaluation re-dispatch every five seconds forever -- found during
the first cross-machine run, where every game was wall-killed and none
completed.
"""

import json
import os
import sqlite3
import unittest

from heurena_server.core import accounts, db
from heurena_server.dispatch import api as dispatch_api
from heurena_server.dispatch import record as records
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T10:00:00Z"
TOKEN = "b" * 64


class ResultCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO sandboxes (token_hash,label,created_at) VALUES (?,?,?)",
                (accounts.hash_token(TOKEN), "t", NOW),
            )
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
                " fingerprint,loaded_at) VALUES ('p','P','versus','s.md','j.py',"
                " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',60000,512,'fp',?)",
                (NOW,),
            )
        dispatch_api.configure(handlers={}, problems_dir=".")

    def make_claimed(self):
        with db.transaction(self.conn) as cur:
            record_id = records.create(
                cur, problem_id="p", seed="s", files={}, players=2, now=NOW
            )
            claimed = records.claim(
                cur, token=TOKEN, now=NOW, deadline="2026-11-19T10:01:00Z"
            )
        return record_id, claimed.key

    def state_of(self, record_id):
        return records.get(self.cur, record_id).state

    def refusals(self):
        return self.cur.execute("SELECT COUNT(*) FROM refusals").fetchone()[0]


class TestRefusal(ResultCase):
    def test_insufficient_memory_returns_the_record_to_the_pool(self):
        record_id, key = self.make_claimed()
        status = dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "insufficient_memory", "detail": "need 4096"}},
        )
        self.assertEqual(status, "ok")
        self.assertEqual(self.state_of(record_id), "created")

    def test_insufficient_memory_is_recorded_so_this_machine_is_passed_over(self):
        record_id, key = self.make_claimed()
        dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "insufficient_memory", "detail": "x"}},
        )
        self.assertEqual(self.refusals(), 1)

    def test_a_refusal_does_not_count_as_an_attempt(self):
        # The evaluation never ran, so `dispatches` must not advance: it is the
        # number of times this game was actually handed out to be run.
        record_id, key = self.make_claimed()
        dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "insufficient_memory", "detail": "x"}},
        )
        self.assertEqual(records.get(self.cur, record_id).dispatches, 0)


class TestFailure(ResultCase):
    def test_a_wall_kill_settles_the_record(self):
        record_id, key = self.make_claimed()
        dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "wall_killed", "detail": "expired"}},
        )
        self.assertEqual(self.state_of(record_id), "finished")

    def test_a_wall_kill_is_not_a_refusal(self):
        # Before the fix this was recorded as a refusal, put back to 'created',
        # and re-dispatched every cooldown -- a loop with no exit.
        _, key = self.make_claimed()
        dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "wall_killed", "detail": "expired"}},
        )
        self.assertEqual(self.refusals(), 0)

    def test_a_crashed_judge_settles_the_record(self):
        record_id, key = self.make_claimed()
        dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "judge_crashed", "detail": "exit 1"}},
        )
        self.assertEqual(self.state_of(record_id), "finished")

    def test_a_failed_evaluation_keeps_its_attempt_count(self):
        record_id, key = self.make_claimed()
        dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "wall_killed", "detail": "x"}},
        )
        self.assertEqual(records.get(self.cur, record_id).dispatches, 1)


class TestMalformedBody(ResultCase):
    def test_a_non_object_body_is_a_bad_request(self):
        self.make_claimed()
        with self.assertRaises(Exception) as caught:
            dispatch_api.result(self.cur, token=TOKEN, now=NOW, body=[1, 2])
        self.assertIn("object", str(caught.exception).lower())

    def test_a_missing_key_is_a_bad_request(self):
        with self.assertRaises(Exception) as caught:
            dispatch_api.result(self.cur, token=TOKEN, now=NOW, body={})
        self.assertIn("key", str(caught.exception).lower())


if __name__ == "__main__":
    unittest.main()