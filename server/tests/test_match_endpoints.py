"""`POST` and `DELETE /match`: the state machine as the user sees it.

The unit tests in test_advance cover what promotion *does*; these cover the
endpoints that request it and the status codes they answer with. Two rules
interact here and are easy to get wrong:

  * a match with an opponent in the pool does not queue -- it starts
  * a match that has started cannot be cancelled

So "can I cancel?" depends on whether anyone else had submitted at the moment
the request was made, which is why these tests build the pool explicitly.
"""

import sqlite3
import unittest

from heurena_server.core.db import create_schema
from heurena_server.core.errors import ApiError
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA
from heurena_server.versus import api as versus_api, advance

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T10:00:00Z"


class MatchCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at) VALUES ('gomoku','G','versus','s.md',"
            " 'judge.py','2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',"
            " 60000,512,'fp',?)", (NOW,))

    def user(self, name):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW))
        uid = self.cur.lastrowid
        versus_api.put_submission(self.cur, user_id=uid, problem_id="gomoku", track="main",
                                  code="code", now=NOW, max_bytes=1024)
        return uid

    def push(self):
        advance.push_queue(self.cur, now=NOW, gate=1)

    def status_of(self, user_id):
        return self.cur.execute(
            "SELECT status FROM matches WHERE user_id=?", (user_id,)).fetchone()[0]


class TestPostMatch(MatchCase):
    def test_a_lone_player_queues(self):
        alice = self.user("alice")
        versus_api.post_match(self.cur, user_id=alice, problem_id="gomoku", track="main", now=NOW)
        self.assertEqual(self.status_of(alice), "queued")

    def test_an_opponent_already_in_the_pool_means_running_after_a_push(self):
        alice, bob = self.user("alice"), self.user("bob")
        versus_api.post_match(self.cur, user_id=alice, problem_id="gomoku", track="main", now=NOW)
        self.push()
        self.assertEqual(self.status_of(alice), "running")

    def test_a_second_match_is_refused(self):
        alice = self.user("alice")
        versus_api.post_match(self.cur, user_id=alice, problem_id="gomoku", track="main", now=NOW)
        with self.assertRaises(ApiError) as caught:
            versus_api.post_match(self.cur, user_id=alice, problem_id="gomoku", track="main", now=NOW)
        self.assertEqual(caught.exception.code, "match_already_active")

    def test_matching_needs_a_submission(self):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES ('x','x',?)",
            (NOW,))
        uid = self.cur.lastrowid
        with self.assertRaises(ApiError) as caught:
            versus_api.post_match(self.cur, user_id=uid, problem_id="gomoku", track="main", now=NOW)
        self.assertEqual(caught.exception.code, "no_submission")


class TestDeleteMatch(MatchCase):
    def test_a_queued_match_is_cancelled(self):
        alice = self.user("alice")
        versus_api.post_match(self.cur, user_id=alice, problem_id="gomoku", track="main", now=NOW)
        versus_api.delete_match(self.cur, user_id=alice, problem_id="gomoku", track="main", now=NOW)
        self.assertEqual(self.status_of(alice), "cancelled")

    def test_a_running_match_cannot_be_cancelled(self):
        alice, bob = self.user("alice"), self.user("bob")
        versus_api.post_match(self.cur, user_id=alice, problem_id="gomoku", track="main", now=NOW)
        self.push()
        self.assertEqual(self.status_of(alice), "running")
        with self.assertRaises(ApiError) as caught:
            versus_api.delete_match(self.cur, user_id=alice, problem_id="gomoku", track="main",
                                    now=NOW)
        self.assertEqual(caught.exception.code, "match_running")

    def test_cancelling_twice_is_a_404(self):
        alice = self.user("alice")
        versus_api.post_match(self.cur, user_id=alice, problem_id="gomoku", track="main", now=NOW)
        versus_api.delete_match(self.cur, user_id=alice, problem_id="gomoku", track="main", now=NOW)
        with self.assertRaises(ApiError) as caught:
            versus_api.delete_match(self.cur, user_id=alice, problem_id="gomoku", track="main",
                                    now=NOW)
        self.assertEqual(caught.exception.code, "no_active_match")

    def test_a_cancelled_player_stays_in_the_pool(self):
        """L18: cancelling does not withdraw the code. Others can still draw them."""
        alice, bob = self.user("alice"), self.user("bob")
        versus_api.post_match(self.cur, user_id=bob, problem_id="gomoku", track="main", now=NOW)
        versus_api.delete_match(self.cur, user_id=bob, problem_id="gomoku", track="main", now=NOW)
        versus_api.post_match(self.cur, user_id=alice, problem_id="gomoku", track="main", now=NOW)
        self.push()
        self.assertEqual(self.status_of(alice), "running",
                         "bob cancelled his own match but his code still plays")


if __name__ == "__main__":
    unittest.main()