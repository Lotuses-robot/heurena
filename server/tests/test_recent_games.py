"""The problem page carries the caller's recent games.

The page already answers "have I submitted?" and "am I in a match?"; "how did
my last few games go?" is the third thing a player wants without a second
request. It rides on the problem page rather than the page making another
call.

**Only the caller's own games.** The problem page is public -- an anonymous
visitor gets the statement -- and a game's participants are the one thing the
contract says nobody else may see ("即使题目已结束，别人也看不到你和谁打过").
An anonymous request therefore gets `null`, not a list of strangers' games.
"""

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from heurena_server.core import db
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import record as records
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus import advance, store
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

    def user(self, name):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW))
        return self.cur.lastrowid

    def match(self, owner, status="running"):
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,?,'running',?,10)", (owner, "gomoku", NOW))
        return self.cur.lastrowid

    def game(self, match_id, a, b, *, result="a_win", finished_at=None):
        """One finished game between a and b, in the given match."""
        def sub(user_id):
            self.cur.execute(
                "INSERT INTO submissions (user_id,problem_id,code,submitted_at)"
                " VALUES (?,?,?,?)", (user_id, "gomoku", "c", NOW))

        record_id = records.create(
            self.cur, problem_id="gomoku", seed="s", files={}, players=2,
            now=finished_at or NOW)
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,"
            " player_a,player_b,outcome) VALUES (?,?,?,?,?,?)",
            (record_id, match_id, 1, a, b, '{"result": "%s"}' % result))
        self.cur.execute(
            "UPDATE records SET state='finished', finished_at=? WHERE id=?",
            (finished_at or NOW, record_id))
        return record_id


class TestRecentGames(RecentCase):
    def test_it_returns_the_newest_first(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice)
        first = self.game(m, alice, bob, finished_at=iso(0))
        second = self.game(m, alice, bob, finished_at=iso(10))

        recent = store.recent_games(self.cur, user_id=alice,
                                    problem_id="gomoku", limit=10)
        self.assertEqual([g["recordId"] for g in recent], [second, first])

    def test_it_caps_at_the_limit(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice)
        for i in range(15):
            self.game(m, alice, bob, finished_at=iso(i))

        recent = store.recent_games(self.cur, user_id=alice,
                                    problem_id="gomoku", limit=10)
        self.assertEqual(len(recent), 10, "the whole point is a bounded list")

    def test_it_only_includes_my_games(self):
        alice, bob = self.user("alice"), self.user("bob")
        carol, dave = self.user("carol"), self.user("dave")
        mine = self.match(alice)
        theirs = self.match(carol)
        self.game(mine, alice, bob)
        self.game(theirs, carol, dave)

        recent = store.recent_games(self.cur, user_id=alice,
                                    problem_id="gomoku", limit=10)
        opponents = {g["opponent"] for g in recent}
        self.assertEqual(opponents, {"bob"},
                         "another pair's game must not appear")

    def test_it_only_includes_this_problem(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at) VALUES ('other','O','versus','s.md',"
            " 'j.py','2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',"
            " 60000,512,'fp',?)", (NOW,))
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,?,'running',?,10)", (alice, "other", NOW))
        other_match = self.cur.lastrowid
        self.game(other_match, alice, bob)

        recent = store.recent_games(self.cur, user_id=alice,
                                    problem_id="gomoku", limit=10)
        self.assertEqual(recent, [], "the response belongs to one problem")

    def test_the_shape_matches_the_games_endpoint(self):
        """The same decoder, so a client uses one renderer for both."""
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice)
        self.game(m, alice, bob, result="a_win")
        self.cur.execute(
            "UPDATE versus_records SET rating_a_before=1500, rating_a_after=1516,"
            " rating_b_before=1500, rating_b_after=1484")

        recent = store.recent_games(self.cur, user_id=alice,
                                    problem_id="gomoku", limit=10)
        full = store.my_games(self.cur, user_id=alice, problem_id="gomoku",
                              page=1, limit=10)["items"]
        self.assertEqual(recent[0], full[0])

    def test_voided_games_are_included_with_no_delta(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice)
        self.game(m, alice, bob, result="a_violation")

        recent = store.recent_games(self.cur, user_id=alice,
                                    problem_id="gomoku", limit=10)
        self.assertEqual(recent[0]["result"], "void_self")
        self.assertIsNone(recent[0]["delta"])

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

        self.assertEqual(
            store.recent_games(self.cur, user_id=alice,
                               problem_id="gomoku", limit=10), [])


class TestProblemPageComposition(unittest.TestCase):
    """The page field, as the route builds it."""

    def test_anonymous_gets_null_not_an_empty_list(self):
        """`null` says "log in to see yours"; `[]` would say "you have none".

        The page is otherwise public: a logged-out visitor must not be shown a
        "no games yet" state they cannot act on.
        """
        import inspect

        import heurena_server.api.app as app_module

        source = inspect.getsource(app_module.create_app)
        self.assertIn('problem["myGames"] = None', source,
                      "the anonymous branch must set myGames explicitly")


if __name__ == "__main__":
    unittest.main()