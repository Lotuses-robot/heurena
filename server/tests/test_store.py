"""Reads and writes the versus tables: submissions, ladder, game history.

Everything here is one query or one small transaction. The tests are about the
queries returning the right rows, because that is where the subtle bugs live:
a ladder that includes players who never played, a history that shows a voided
game as a loss, a submission that leaves the player out of the pool.

Nothing here touches HTTP. The shapes returned are dicts the api layer can
serialise without further decisions.
"""

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from heurena_server.core import accounts
from heurena_server.core.db import create_schema
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
from heurena_server.versus import store

NOW = "2026-11-19T10:00:00Z"


def iso(seconds: int) -> str:
    base = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at)"
            " VALUES ('gomoku','G','versus','s.md','judge.py',?,?,60000,512,'fp',?)",
            (iso(-86400), iso(86400), NOW),
        )

    def user(self, name):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW),
        )
        return self.cur.lastrowid

    def submitted(self, user_id, code="code", problem="gomoku"):
        self.cur.execute(
            "INSERT INTO submissions (user_id,problem_id,code,submitted_at)"
            " VALUES (?,?,?,?)",
            (user_id, problem, code, NOW),
        )
        self.cur.execute(
            "INSERT INTO ratings (user_id,problem_id,value,updated_at)"
            " VALUES (?,?,1500,?) ON CONFLICT DO NOTHING",
            (user_id, problem, NOW),
        )
        return self.cur.lastrowid

    def game(self, owner, opponent, *, verdict=None, a_rating=None, b_rating=None,
             match_id=None):
        """Insert a finished game with an outcome, bypassing dispatch."""
        if match_id is None:
            # One active match per user; reuse the owner's if one exists so a
            # test can record several games for the same player.
            row = self.cur.execute(
                "SELECT id FROM matches WHERE user_id=? AND problem_id='gomoku'"
                " AND status IN ('queued','running')",
                (owner,),
            ).fetchone()
            if row:
                match_id = row[0]
            else:
                self.cur.execute(
                    "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
                    " VALUES (?,?,'running',?,10)",
                    (owner, "gomoku", NOW),
                )
                match_id = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO records (problem_id,seed,files,players,state,created_at)"
            " VALUES ('gomoku','seed','{}',2,'finished',?)",
            (NOW,),
        )
        record_id = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,player_a,"
            " player_b,outcome,rating_a_before,rating_a_after,rating_b_before,"
            " rating_b_after) VALUES (?,?,1,?,?,?,?,?,?,?)",
            (
                record_id, match_id, owner, opponent,
                None if verdict is None else '{"result":"%s"}' % verdict,
                a_rating, b_rating, a_rating, b_rating,
            ),
        )
        return record_id


class TestSubmission(StoreCase):
    def test_the_new_submission_becomes_active(self):
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku",
                     code="# v1", now=NOW)
        active = store.active_submission(self.cur, user_id=alice, problem_id="gomoku")
        self.assertEqual(active["code"], "# v1")
        self.assertFalse(active["frozen"])
        self.assertFalse(active["ever_frozen"])

    def test_previous_submissions_are_kept_but_inactive(self):
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku", code="# v1", now=NOW)
        store.submit(self.cur, user_id=alice, problem_id="gomoku", code="# v2", now=NOW)
        rows = self.cur.execute(
            "SELECT code, is_active FROM submissions WHERE user_id=? ORDER BY id",
            (alice,),
        ).fetchall()
        self.assertEqual(rows, [("# v1", 0), ("# v2", 1)])

    def test_submitting_creates_the_rating_row(self):
        # Without this a new player is never in anyone's pool and never plays.
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku", code="x", now=NOW)
        self.assertEqual(
            self.cur.execute(
                "SELECT value FROM ratings WHERE user_id=? AND problem_id='gomoku'",
                (alice,),
            ).fetchone()[0],
            1500,
        )

    def test_resubmitting_does_not_reset_the_rating(self):
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku", code="x", now=NOW)
        self.cur.execute(
            "UPDATE ratings SET value=1700 WHERE user_id=? AND problem_id='gomoku'",
            (alice,),
        )
        store.submit(self.cur, user_id=alice, problem_id="gomoku", code="y", now=NOW)
        self.assertEqual(
            self.cur.execute(
                "SELECT value FROM ratings WHERE user_id=? AND problem_id='gomoku'",
                (alice,),
            ).fetchone()[0],
            1700,
        )

    def test_resubmitting_clears_a_freeze(self):
        # L22: violation removes you; resubmitting is how you come back.
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku", code="x", now=NOW)
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND is_active=1",
            (NOW, alice),
        )
        store.submit(self.cur, user_id=alice, problem_id="gomoku", code="y", now=NOW)
        active = store.active_submission(self.cur, user_id=alice, problem_id="gomoku")
        self.assertFalse(active["frozen"])

    def test_frozen_is_reported_on_the_active_submission(self):
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku", code="x", now=NOW)
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND is_active=1",
            (NOW, alice),
        )
        self.assertTrue(
            store.active_submission(
                self.cur, user_id=alice, problem_id="gomoku"
            )["frozen"]
        )

    def test_no_submission_is_none(self):
        alice = self.user("alice")
        self.assertIsNone(
            store.active_submission(self.cur, user_id=alice, problem_id="gomoku")
        )


class TestLadder(StoreCase):
    def test_a_player_who_never_played_is_not_listed(self):
        # Alice and Bob play; Carol submits and never plays. Only the first two
        # belong on the ladder -- 1500 alone is not a rank.
        alice, bob, carol = self.user("alice"), self.user("bob"), self.user("carol")
        for uid in (alice, bob, carol):
            self.submitted(uid)
        self.game(alice, bob, verdict="a_win", a_rating=1500, b_rating=1500)
        names = [row["username"] for row in store.ladder(self.cur, problem_id="gomoku")]
        self.assertIn("alice", names)
        self.assertIn("bob", names)
        self.assertNotIn("carol", names)

    def test_ordered_by_rating_descending(self):
        a, b, c = self.user("a"), self.user("b"), self.user("c")
        for uid in (a, b, c):
            self.submitted(uid)
        self.game(a, b, verdict="a_win")
        self.game(c, b, verdict="a_win")
        self.cur.execute("UPDATE ratings SET value=1600 WHERE user_id=?", (a,))
        self.cur.execute("UPDATE ratings SET value=1700 WHERE user_id=?", (c,))
        names = [row["username"] for row in store.ladder(self.cur, problem_id="gomoku")]
        self.assertEqual(names[:2], ["c", "a"])

    def test_ties_are_ordered_deterministically(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        first = [r["username"] for r in store.ladder(self.cur, problem_id="gomoku")]
        second = [r["username"] for r in store.ladder(self.cur, problem_id="gomoku")]
        self.assertEqual(first, second)

    def test_my_rank_is_returned(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.game(b, a, verdict="b_win")
        self.cur.execute("UPDATE ratings SET value=1600 WHERE user_id=?", (a,))
        self.cur.execute("UPDATE ratings SET value=1500 WHERE user_id=?", (b,))
        rows = store.ladder(self.cur, problem_id="gomoku")
        self.assertEqual(rows[0]["username"], "a")
        self.assertEqual(rows[0]["rank"], 1)

    def test_a_frozen_player_is_not_on_the_ladder(self):
        # L46. This test used to assert the opposite ("being frozen stops new
        # games, not the record of the old ones"). The decision changed: a
        # frozen player is out until they resubmit, so the ladder flickers.
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND is_active=1",
            (NOW, a),
        )
        names = [r["username"] for r in store.ladder(self.cur, problem_id="gomoku")]
        self.assertNotIn("a", names)
        self.assertIn("b", names)

    def test_a_resubmission_puts_a_frozen_player_back(self):
        # L22: resubmitting is the way back. The old row keeps `frozen_at`,
        # so `ever_frozen` stays true -- the ladder must look at the active row.
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND is_active=1",
            (NOW, a),
        )
        self.assertNotIn(
            "a", [r["username"] for r in store.ladder(self.cur, problem_id="gomoku")]
        )
        store.submit(self.cur, user_id=a, problem_id="gomoku",
                     code="new code", now=NOW)
        self.assertIn(
            "a", [r["username"] for r in store.ladder(self.cur, problem_id="gomoku")]
        )
        active = store.active_submission(self.cur, user_id=a, problem_id="gomoku")
        self.assertFalse(active["frozen"])
        self.assertTrue(active["ever_frozen"])

    def test_everyone_frozen_is_an_empty_ladder(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.cur.execute("UPDATE submissions SET frozen_at=?", (NOW,))
        self.assertEqual(
            store.ladder(self.cur, problem_id="gomoku"), []
        )

    def test_the_live_ladder_ignores_a_snapshot(self):
        # L47: the live endpoint exists so a client can see the recomputed
        # table after the problem ended. The snapshot does not hide it.
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.cur.execute(
            "INSERT INTO rating_snapshots (problem_id,user_id,rating,rank,frozen_at)"
            " VALUES ('gomoku',?,1600,1,?)",
            (a, NOW),
        )
        self.assertEqual([r["username"] for r in store.ladder(
            self.cur, problem_id="gomoku")], ["a"])
        live = store.live_ladder(self.cur, problem_id="gomoku")
        self.assertEqual({r["username"] for r in live}, {"a", "b"})

    def test_a_snapshot_replaces_the_live_ladder_once_frozen(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.cur.execute(
            "INSERT INTO rating_snapshots (problem_id,user_id,rating,rank,frozen_at)"
            " VALUES ('gomoku',?,1600,1,?)",
            (a, NOW),
        )
        rows = store.ladder(self.cur, problem_id="gomoku")
        self.assertEqual([r["username"] for r in rows], ["a"])


class TestGameHistory(StoreCase):
    def play(self, owner, opponent, verdict):
        """Record one finished game between two already-submitted players."""
        for uid in (owner, opponent):
            exists = self.cur.execute(
                "SELECT 1 FROM submissions WHERE user_id=? AND problem_id='gomoku'"
                " AND is_active=1",
                (uid,),
            ).fetchone()
            if not exists:
                self.submitted(uid)
        return self.game(
            owner, opponent, verdict=verdict, a_rating=1500, b_rating=1500
        )

    def test_my_games_from_both_sides(self):
        alice, bob, carol = self.user("alice"), self.user("bob"), self.user("carol")
        self.play(alice, bob, "a_win")   # alice is player_a
        self.play(carol, alice, "b_win") # alice is player_b
        rows = store.my_games(self.cur, user_id=alice, problem_id="gomoku")["items"]
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["opponent"] for r in rows}, {"bob", "carol"})

    def test_win_and_loss_are_from_my_side(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.play(alice, bob, "a_win")
        rows = store.my_games(self.cur, user_id=alice, problem_id="gomoku")["items"]
        self.assertEqual(rows[0]["result"], "win")
        rows = store.my_games(self.cur, user_id=bob, problem_id="gomoku")["items"]
        self.assertEqual(rows[0]["result"], "loss")

    def test_draw(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.play(alice, bob, "draw")
        self.assertEqual(
            store.my_games(self.cur, user_id=alice, problem_id="gomoku")["items"][0]["result"],
            "draw",
        )

    def test_violation_is_reported_from_both_sides(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.play(alice, bob, "a_violation")
        mine = store.my_games(self.cur, user_id=alice, problem_id="gomoku")["items"][0]
        theirs = store.my_games(self.cur, user_id=bob, problem_id="gomoku")["items"][0]
        self.assertEqual(mine["result"], "void_self")
        self.assertEqual(theirs["result"], "void_opponent")

    def test_a_voided_game_has_no_rating_change(self):
        alice, bob = self.user("alice"), self.user("bob")
        for uid in (alice, bob):
            self.submitted(uid)
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,'gomoku','aborted',?,10)",
            (alice, NOW),
        )
        match_id = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO records (problem_id,seed,files,players,state,created_at)"
            " VALUES ('gomoku','s','{}',2,'finished',?)",
            (NOW,),
        )
        record_id = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,player_a,"
            " player_b,outcome) VALUES (?,?,1,?,?,?)",
            (record_id, match_id, alice, bob, '{"result":"a_violation"}'),
        )
        row = store.my_games(self.cur, user_id=alice, problem_id="gomoku")["items"][0]
        self.assertIsNone(row["delta"])

    def test_unfinished_games_are_not_listed(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.submitted(alice)
        self.submitted(bob)
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,'gomoku','running',?,10)",
            (alice, NOW),
        )
        match_id = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO records (problem_id,seed,files,players,state,created_at)"
            " VALUES ('gomoku','s','{}',2,'created',?)",
            (NOW,),
        )
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,player_a,"
            " player_b) VALUES (?,?,1,?,?)",
            (self.cur.lastrowid, match_id, alice, bob),
        )
        self.assertEqual(
            store.my_games(self.cur, user_id=alice, problem_id="gomoku")["items"], []
        )

    def test_newest_first(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.play(alice, bob, "a_win")
        newer = self.play(alice, bob, "b_win")
        rows = store.my_games(self.cur, user_id=alice, problem_id="gomoku")["items"]
        self.assertEqual(rows[0]["recordId"], newer)


if __name__ == "__main__":
    unittest.main()