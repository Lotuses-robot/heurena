"""`GET /ladder` and `GET /ladder/live`: which table each one reads.

Two endpoints, one shape. The difference is which rows they return:

* `/ladder` follows the problem's phase -- a frozen snapshot once one exists
  (L14), the live table before that.
* `/ladder/live` always recomputes from `ratings`, even after the end (L47).
  That is what makes the two distinguishable from a client: same `status`,
  different rows.

Both exclude a currently frozen player (L46). The tests build the state
directly; the matching rules are covered in test_store and test_advance.
"""

import sqlite3
import unittest

from heurena_server.core.db import create_schema
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import record as records
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus import api as versus_api
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T10:00:00Z"
FUTURE = "2027-01-01T00:00:00Z"


class LadderCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at) VALUES ('gomoku','G','versus','s.md',"
            " 'judge.py','2026-01-01T00:00:00Z',?,60000,512,'fp',?)",
            (FUTURE, NOW))

    def user(self, name):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW))
        uid = self.cur.lastrowid
        versus_api.put_submission(self.cur, user_id=uid, problem_id="gomoku", track="main",
                                  code="code", now=NOW, max_bytes=1024)
        return uid

    def game(self, a, b):
        match_id = self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,?,'finished',?,10)", (a, "gomoku", NOW)).lastrowid
        record_id = records.create(
            self.cur, problem_id="gomoku", seed="s", files={}, players=2, now=NOW)
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,"
            " player_a,player_b,outcome) VALUES (?,?,1,?,?,'{\"result\": \"a_win\", \"reason\": \"test\", \"aTags\": [], \"bTags\": []}')",
            (record_id, match_id, a, b))
        self.cur.execute(
            "UPDATE records SET state='finished' WHERE id=?", (record_id,))

    def freeze(self, user_id):
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND is_active=1",
            (NOW, user_id))

    def snapshot(self, user_id, rating=1600, rank=1):
        self.cur.execute(
            "INSERT INTO rating_snapshots (problem_id,user_id,rating,rank,frozen_at)"
            " VALUES ('gomoku',?,?,?,?)", (user_id, rating, rank, NOW))

    def names(self, payload):
        return [row["username"] for row in payload["items"]]


class TestBothLaddersAgreeBeforeTheEnd(LadderCase):
    def test_before_a_snapshot_the_two_are_identical(self):
        a, b = self.user("a"), self.user("b")
        self.game(a, b)
        first = versus_api.ladder(self.cur, problem_id="gomoku", track="main", user_id=None)
        second = versus_api.live_ladder(self.cur, problem_id="gomoku", track="main", user_id=None)
        self.assertEqual(first, second)

    def test_status_is_the_same_on_both(self):
        self.user("a")
        self.assertEqual(
            versus_api.ladder(self.cur, problem_id="gomoku", track="main", user_id=None)["status"],
            versus_api.live_ladder(self.cur, problem_id="gomoku", track="main",
                                   user_id=None)["status"])


class TestAfterTheFreeze(LadderCase):
    def test_ladder_reads_the_snapshot_and_live_reads_the_table(self):
        a, b = self.user("a"), self.user("b")
        self.game(a, b)
        self.snapshot(a, rating=1600, rank=1)
        self.assertEqual(
            self.names(versus_api.ladder(self.cur, problem_id="gomoku", track="main", user_id=None)),
            ["a"])
        self.assertEqual(
            set(self.names(versus_api.live_ladder(
                self.cur, problem_id="gomoku", track="main", user_id=None))),
            {"a", "b"})

    def test_the_snapshot_wins_on_the_plain_endpoint(self):
        """`/ladder` stays authoritative; the live one is the extra view."""
        a, b = self.user("a"), self.user("b")
        self.game(a, b)
        self.cur.execute("UPDATE ratings SET value=1700 WHERE user_id=?", (b,))
        self.snapshot(a, rating=1200, rank=1)
        frozen = versus_api.ladder(self.cur, problem_id="gomoku", track="main", user_id=None)
        live = versus_api.live_ladder(self.cur, problem_id="gomoku", track="main", user_id=None)
        self.assertEqual(frozen["items"][0]["rating"], 1200)
        self.assertEqual(live["items"][0]["username"], "b")
        self.assertEqual(live["items"][0]["rating"], 1700)

    def test_both_report_ended(self):
        a, b = self.user("a"), self.user("b")
        self.game(a, b)
        self.snapshot(a)
        self.assertEqual(
            versus_api.ladder(self.cur, problem_id="gomoku", track="main", user_id=None)["status"],
            "ended")
        self.assertEqual(
            versus_api.live_ladder(self.cur, problem_id="gomoku", track="main",
                                   user_id=None)["status"],
            "ended")


class TestFrozenPlayersAreOnNeither(LadderCase):
    def test_frozen_is_absent_from_both(self):
        a, b = self.user("a"), self.user("b")
        self.game(a, b)
        self.freeze(a)
        for endpoint in (versus_api.ladder, versus_api.live_ladder):
            payload = endpoint(self.cur, problem_id="gomoku", track="main",
                               user_id=None)
            self.assertNotIn("a", self.names(payload), endpoint.__name__)
            self.assertIn("b", self.names(payload), endpoint.__name__)

    def test_frozen_after_the_freeze_only_leaves_the_live_one(self):
        """The snapshot is a photograph: freezing later does not rewrite it."""
        a, b = self.user("a"), self.user("b")
        self.game(a, b)
        self.snapshot(a)
        self.snapshot(b, rating=1400, rank=2)
        self.freeze(b)
        self.assertEqual(
            self.names(versus_api.ladder(self.cur, problem_id="gomoku", track="main", user_id=None)),
            ["a", "b"])
        self.assertEqual(
            self.names(versus_api.live_ladder(
                self.cur, problem_id="gomoku", track="main", user_id=None)),
            ["a"])

    def test_me_is_null_for_a_frozen_self(self):
        a, b = self.user("a"), self.user("b")
        self.game(a, b)
        self.freeze(a)
        payload = versus_api.live_ladder(self.cur, problem_id="gomoku", track="main", user_id=a)
        self.assertIsNone(payload["me"])

    def test_me_is_present_when_not_frozen(self):
        a, b = self.user("a"), self.user("b")
        self.game(a, b)
        payload = versus_api.live_ladder(self.cur, problem_id="gomoku", track="main", user_id=b)
        self.assertIsNotNone(payload["me"])
        self.assertEqual(payload["me"]["rank"], 2)


class TestUnknownProblem(LadderCase):
    def test_the_live_endpoint_404s(self):
        from heurena_server.core.errors import ApiError

        with self.assertRaises(ApiError) as caught:
            versus_api.live_ladder(self.cur, problem_id="ghost", track="main", user_id=None)
        self.assertEqual(caught.exception.status, 404)


if __name__ == "__main__":
    unittest.main()