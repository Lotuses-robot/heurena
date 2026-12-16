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
                " starts_at,ends_at,total_memory_mb,"
                " fingerprint,loaded_at) VALUES ('p','P','versus','s.md','j.py',"
                " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',512,'fp',?)",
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
    def test_the_refusal_is_stored_as_a_token_hash(self):
        record_id, key = self.make_claimed()
        dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "insufficient_memory", "detail": "x"}},
        )
        stored = self.cur.execute(
            "SELECT sandbox_token_hash FROM refusals WHERE record_id=?",
            (record_id,)).fetchone()[0]
        self.assertEqual(stored, accounts.hash_token(TOKEN))
        self.assertNotEqual(stored, TOKEN)

    def test_no_plaintext_token_exists_in_records_or_refusals(self):
        record_id, key = self.make_claimed()
        dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "insufficient_memory", "detail": "x"}},
        )
        self.assertEqual(
            self.cur.execute(
                "SELECT COUNT(*) FROM records WHERE sandbox_token_hash=?",
                (TOKEN,)).fetchone()[0], 0)
        self.assertEqual(
            self.cur.execute(
                "SELECT COUNT(*) FROM refusals WHERE sandbox_token_hash=?",
                (TOKEN,)).fetchone()[0], 0)

    def test_the_refusing_machine_still_cools_down_after_hashing(self):
        record_id, key = self.make_claimed()
        dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "insufficient_memory", "detail": "x"}},
        )
        self.assertIsNone(
            records.claim(self.cur, token=TOKEN, now=NOW,
                          deadline="2026-11-19T10:01:00Z"),
            "the cooldown comparison must hash both sides")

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


class TestUnusableOutcome(ResultCase):
    """A judge that answers outside the contract must not wedge its match.

    Measured 2026-11-25: an outcome missing `reason` made `settle.apply` raise,
    the unhandled exception rolled the transaction back (undoing
    `records.finish`), the sandbox retried five times, the reclaim timer
    re-dispatched the *same judge*, and the match never advanced. `_failure_streak`
    could not help -- it counts finished records with no verdict, and this
    record never became finished.

    The fix settles it as a failed evaluation: finished, no verdict, streak
    advanced. These tests are the ones that would have caught it.
    """

    def setUp(self):
        super().setUp()

        def bad_handler(cur, *, record_id, outcome, now):
            from heurena_server.versus.rules import outcomes
            outcomes.parse_outcome(outcome)       # raises for a bad payload

        dispatch_api.configure(handlers={"versus": bad_handler}, problems_dir=".",
                               advancers={})

    def answer(self, key, outcome):
        return dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": True, "outcome": outcome},
        )

    def test_an_outcome_missing_reason_is_settled_not_raised(self):
        record_id, key = self.make_claimed()
        status = self.answer(key, {"result": "a_win", "aTags": [], "bTags": []})
        self.assertEqual(status, "unusable")
        self.assertEqual(self.state_of(record_id), "finished")

    def test_an_outcome_missing_tags_is_settled_not_raised(self):
        record_id, key = self.make_claimed()
        status = self.answer(key, {"result": "a_win", "reason": "five"})
        self.assertEqual(status, "unusable")
        self.assertEqual(self.state_of(record_id), "finished")

    def test_the_record_is_not_left_dispatched(self):
        """The whole point: a stranded record is re-dispatched forever."""
        record_id, key = self.make_claimed()
        self.answer(key, {"result": "a_win"})
        self.assertNotEqual(self.state_of(record_id), "dispatched")

    def test_no_verdict_is_written(self):
        """A failed evaluation settles with no verdict -- that is what the
        match logic reads to count a failure streak."""
        record_id, key = self.make_claimed()
        self.answer(key, {"result": "a_win"})
        row = self.cur.execute(
            "SELECT outcome, verdict FROM versus_records WHERE record_id=?",
            (record_id,)).fetchone()
        self.assertIsNone(row, "no versus half was created, so nothing is written")

    def test_the_answer_is_no_longer_a_500(self):
        """The route maps 'unusable' to 200 so the sandbox stops retrying."""
        import inspect
        from heurena_server.api import app as app_module
        source = inspect.getsource(app_module.create_app)
        self.assertIn('"unusable"', source)

    def test_a_valid_outcome_still_returns_ok(self):
        """The new path must not swallow the normal one."""
        record_id, key = self.make_claimed()
        status = self.answer(
            key, {"result": "a_win", "reason": "five_in_a_row",
                  "aTags": ["black_win"], "bTags": ["white_lose"]})
        self.assertEqual(status, "ok")


if __name__ == "__main__":
    unittest.main()

class TestEvaluationFailureKindMapping(unittest.TestCase):
    """D15/T2: every non-refusal ok:false kind goes to the advancer as an
    evaluation failure, not a failed player score."""

    def setUp(self):
        from heurena_server.engineering.schema import SCHEMA as ENG_SCHEMA
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS + (ENG_SCHEMA,))
        self.cur = self.conn.cursor()
        self.calls = []
        dispatch_api.configure(
            handlers={}, problems_dir=".",
            advancers={"engineering": lambda cur, **kw: self.calls.append(kw)})
        with db.transaction(self.conn) as cur:
            cur.execute(
                "INSERT INTO sandboxes (token_hash,label,created_at) VALUES (?,?,?)",
                (accounts.hash_token(TOKEN), "t", NOW))
            cur.execute(
                "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
                " starts_at,ends_at,total_memory_mb,fingerprint,loaded_at)"
                " VALUES ('p','P','engineering','s.md','j.py',"
                " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',512,'fp',?)",
                (NOW,))

    def tearDown(self):
        dispatch_api.configure(handlers={}, problems_dir=".", advancers={})
        self.conn.close()

    def claim(self):
        with db.transaction(self.conn) as cur:
            rid = records.create(
                cur, problem_id="p", seed="s", files={}, players=1, now=NOW)
            claimed = records.claim(
                cur, token=TOKEN, now=NOW, deadline="2026-11-19T10:01:00Z")
        return rid, claimed.key

    def test_non_refusal_kinds_reach_the_advancer_and_finish(self):
        for kind in ("wall_killed", "internal_error", "mem_killed",
                     "judge_crashed", "no_outcome", "key_duplicate"):
            with self.subTest(kind=kind):
                self.calls.clear()
                rid, key = self.claim()
                status = dispatch_api.result(
                    self.cur, token=TOKEN, now=NOW,
                    body={"key": key, "ok": False,
                          "error": {"kind": kind, "detail": "x"}})
                self.assertEqual(status, "ok")
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(self.state_of(rid), "finished")

    def test_insufficient_memory_is_still_a_refusal(self):
        self.calls.clear()
        rid, key = self.claim()
        dispatch_api.result(
            self.cur, token=TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "insufficient_memory", "detail": "x"}})
        self.assertEqual(self.calls, [])
        self.assertEqual(self.state_of(rid), "created")

    def state_of(self, rid):
        return records.get(self.cur, rid).state
