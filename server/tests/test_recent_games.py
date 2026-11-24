"""One player's games, read from the problem feed filtered by `by`.

This file used to test `store.recent_games`, the relative view the problem
page carried ("my opponent, my result, my delta"). Since L53 the problem page
carries no session data at all, so that view had no caller and was removed;
the client now asks `GET /games?by=<me>&limit=10` and reads the neutral rows.

The properties this file guards did not change with that move -- newest
first, bounded, only this player, only this problem, voided games included --
only the entry point did.
"""

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from heurena_server.core import db
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import record as records
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus import store
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T12:00:00Z"


def iso(seconds: int) -> str:
    base = datetime(2026, 11, 19, 12, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class RecentCase(unittest.TestCase):
    """Builds finished games directly, so ordering is what is under test."""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        db.create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at) VALUES ('gomoku','G','versus','s.md',"
            " 'judge.py','2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',"
            " 60000,512,'fp',?)", (NOW,))

    def tearDown(self):
        self.conn.close()

    def user(self, name):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW))
        return self.cur.lastrowid

    def match(self, owner, problem="gomoku"):
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,?,'running',?,10)", (owner, problem, NOW))
        return self.cur.lastrowid

    def game(self, match_id, a, b, *, result="a_win", finished_at=None):
        """One finished game between a and b, in the given match."""
        record_id = records.create(
            self.cur, problem_id="gomoku", seed="s", files={}, players=2,
            now=finished_at or NOW)
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,"
            " player_a,player_b,outcome) VALUES (?,?,?,?,?,?)",
            (record_id, match_id, 1, a, b,
             '{"result": "%s", "reason": "test",'
             ' "aTags": [], "bTags": []}' % result))
        self.cur.execute(
            "UPDATE records SET state='finished', finished_at=? WHERE id=?",
            (finished_at or NOW, record_id))
        return record_id

    def mine(self, user_id, limit=10, track="main"):
        return store.games(self.cur, problem_id="gomoku", track=track,
                           by=user_id, page=1, limit=limit)["items"]

    def opponents(self, user_id, rows):
        return {r["playerA"] if r["playerB"] == user_id else r["playerB"]
                for r in rows}


class TestOnePlayersGames(RecentCase):
    def test_newest_first(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice)
        first = self.game(m, alice, bob, finished_at=iso(0))
        second = self.game(m, alice, bob, finished_at=iso(10))
        self.assertEqual([g["recordId"] for g in self.mine(alice)],
                         [second, first])

    def test_the_limit_bounds_the_list(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice)
        for i in range(15):
            self.game(m, alice, bob, finished_at=iso(i))
        self.assertEqual(len(self.mine(alice, limit=10)), 10)

    def test_only_this_players_games(self):
        alice, bob = self.user("alice"), self.user("bob")
        carol, dave = self.user("carol"), self.user("dave")
        self.game(self.match(alice), alice, bob)
        self.game(self.match(carol), carol, dave)
        rows = self.mine(alice)
        self.assertEqual(self.opponents(alice, rows), {"bob"},
                         "another pair's game must not appear")

    def test_only_this_problem(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at) VALUES ('other','O','versus','s.md',"
            " 'j.py','2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',"
            " 60000,512,'fp',?)", (NOW,))
        self.game(self.match(alice, "other"), alice, bob)
        self.assertEqual(
            store.games(self.cur, problem_id="gomoku", track="main",
                        by=alice, page=1, limit=10)["items"], [],
            "the response belongs to one problem")

    def test_the_player_appears_on_either_side(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.game(self.match(alice), alice, bob)   # alice is player_a
        self.game(self.match(bob), bob, alice)     # alice is player_b
        self.assertEqual(len(self.mine(alice)), 2)

    def test_a_voided_game_is_included(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.game(self.match(alice), alice, bob, result="a_violation")
        row = self.mine(alice)[0]
        self.assertEqual(row["result"], "a_violation")
        self.assertIsNone(row["ratingAAfter"],
                          "a voided game moves no rating")

    def test_an_unfinished_game_is_not_listed(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice)
        record_id = records.create(
            self.cur, problem_id="gomoku", seed="s", files={}, players=2,
            now=NOW)
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,"
            " player_a,player_b) VALUES (?,?,?,?,?)",
            (record_id, m, 1, alice, bob))
        self.assertEqual(self.mine(alice), [])


class TestThePageCarriesNoSessionData(unittest.TestCase):
    """L53: the problem page is the same for every caller."""

    def test_the_route_reads_no_session(self):
        import inspect

        import heurena_server.api.app as app_module

        source = inspect.getsource(app_module.create_app)
        start = source.index("async def problem_detail")
        end = source.index("@app.get", start)
        body = source[start:end]
        # Strip the docstring: it may *describe* what is gone.
        code = body.split('"""')[0] + body.split('"""', 2)[-1]
        for forbidden in ("current_user", "require_user", "myTracks",
                          "myGames", "mySubmission", "myMatch"):
            self.assertNotIn(forbidden, code,
                             f"the problem page must not touch {forbidden}")


if __name__ == "__main__":
    unittest.main()