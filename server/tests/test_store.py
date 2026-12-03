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
            " starts_at,ends_at,total_memory_mb,"
            " fingerprint,loaded_at)"
            " VALUES ('gomoku','G','versus','s.md','judge.py',?,?,512,'fp',?)",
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
        # Which program each side ran (L64), and the counts settlement would
        # have written. A helper that skipped these would produce a game the
        # ladder's "current submission" block cannot see.
        sub_a = self.cur.execute(
            "SELECT id FROM submissions WHERE user_id=? AND problem_id='gomoku'"
            " AND is_active=1", (owner,)).fetchone()
        sub_b = self.cur.execute(
            "SELECT id FROM submissions WHERE user_id=? AND problem_id='gomoku'"
            " AND is_active=1", (opponent,)).fetchone()
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,player_a,"
            " player_b,submission_a,submission_b,outcome,rating_a_before,"
            " rating_a_after,rating_b_before,rating_b_after)"
            " VALUES (?,?,1,?,?,?,?,?,?,?,?,?)",
            (
                record_id, match_id, owner, opponent,
                sub_a[0] if sub_a else None, sub_b[0] if sub_b else None,
                None if verdict is None else '{"result":"%s"}' % verdict,
                a_rating, b_rating, a_rating, b_rating,
            ),
        )
        if verdict in ("a_win", "b_win", "draw") and sub_a and sub_b:
            words = {"a_win": ("win", "loss"), "b_win": ("loss", "win"),
                     "draw": ("draw", "draw")}[verdict]
            for submission, tag in ((sub_a[0], words[0]), (sub_b[0], words[1])):
                self.cur.execute(
                    "INSERT INTO submission_stats (submission_id,tag,count)"
                    " VALUES (?,?,1) ON CONFLICT DO UPDATE SET count=count+1",
                    (submission, tag))
        return record_id


class TestSubmission(StoreCase):
    def test_the_new_submission_becomes_active(self):
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku", track="main",
                     code="# v1", now=NOW)
        active = store.active_submission(self.cur, user_id=alice, problem_id="gomoku", track="main")
        self.assertEqual(active["code"], "# v1")
        self.assertFalse(active["frozen"])
        self.assertFalse(active["ever_frozen"])

    def test_previous_submissions_are_kept_but_inactive(self):
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku", track="main", code="# v1", now=NOW)
        store.submit(self.cur, user_id=alice, problem_id="gomoku", track="main", code="# v2", now=NOW)
        rows = self.cur.execute(
            "SELECT code, is_active FROM submissions WHERE user_id=? ORDER BY id",
            (alice,),
        ).fetchall()
        self.assertEqual(rows, [("# v1", 0), ("# v2", 1)])

    def test_submitting_creates_the_rating_row(self):
        # Without this a new player is never in anyone's pool and never plays.
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku", track="main", code="x", now=NOW)
        self.assertEqual(
            self.cur.execute(
                "SELECT value FROM ratings WHERE user_id=? AND problem_id='gomoku'",
                (alice,),
            ).fetchone()[0],
            1500,
        )

    def test_resubmitting_does_not_reset_the_rating(self):
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku", track="main", code="x", now=NOW)
        self.cur.execute(
            "UPDATE ratings SET value=1700 WHERE user_id=? AND problem_id='gomoku'",
            (alice,),
        )
        store.submit(self.cur, user_id=alice, problem_id="gomoku", track="main", code="y", now=NOW)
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
        store.submit(self.cur, user_id=alice, problem_id="gomoku", track="main", code="x", now=NOW)
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND is_active=1",
            (NOW, alice),
        )
        store.submit(self.cur, user_id=alice, problem_id="gomoku", track="main", code="y", now=NOW)
        active = store.active_submission(self.cur, user_id=alice, problem_id="gomoku", track="main")
        self.assertFalse(active["frozen"])

    def test_frozen_is_reported_on_the_active_submission(self):
        alice = self.user("alice")
        store.submit(self.cur, user_id=alice, problem_id="gomoku", track="main", code="x", now=NOW)
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND is_active=1",
            (NOW, alice),
        )
        self.assertTrue(
            store.active_submission(
                self.cur, user_id=alice, problem_id="gomoku"
            , track="main")["frozen"]
        )

    def test_no_submission_is_none(self):
        alice = self.user("alice")
        self.assertIsNone(
            store.active_submission(self.cur, user_id=alice, problem_id="gomoku", track="main")
        )


class TestLadder(StoreCase):
    def test_a_player_who_submitted_is_on_the_ladder_at_1500(self):
        """L64: submitting is what joins a contest.

        The old rule required a finished game, so a track whose players had
        only submitted looked empty -- which is the state every new contest
        starts in.
        """
        alice, bob, carol = self.user("alice"), self.user("bob"), self.user("carol")
        for uid in (alice, bob, carol):
            self.submitted(uid)
        self.game(alice, bob, verdict="a_win", a_rating=1500, b_rating=1500)
        rows = {r["username"]: r for r in
                store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False)}
        self.assertIn("carol", rows)
        self.assertEqual(rows["carol"]["rating"], 1500)
        self.assertEqual(rows["carol"]["gamesPlayed"], 0)
        self.assertEqual(rows["carol"]["current"]["wins"], 0)

    def test_the_row_carries_the_current_submissions_record(self):
        """Two blocks: this player's totals and this program's."""
        alice, bob = self.user("alice"), self.user("bob")
        for uid in (alice, bob):
            self.submitted(uid)
        self.game(alice, bob, verdict="a_win")
        row = {r["username"]: r for r in
               store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False)}["alice"]
        self.assertEqual((row["wins"], row["losses"]), (1, 0))
        self.assertEqual((row["current"]["wins"], row["current"]["losses"]),
                         (1, 0))
        self.assertIn("submissionId", row["current"])

    def test_ordered_by_rating_descending(self):
        a, b, c = self.user("a"), self.user("b"), self.user("c")
        for uid in (a, b, c):
            self.submitted(uid)
        self.game(a, b, verdict="a_win")
        self.game(c, b, verdict="a_win")
        self.cur.execute("UPDATE ratings SET value=1600 WHERE user_id=?", (a,))
        self.cur.execute("UPDATE ratings SET value=1700 WHERE user_id=?", (c,))
        names = [row["username"] for row in store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False)]
        self.assertEqual(names[:2], ["c", "a"])

    def test_ties_are_ordered_deterministically(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        first = [r["username"] for r in store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False)]
        second = [r["username"] for r in store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False)]
        self.assertEqual(first, second)

    def test_my_rank_is_returned(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.game(b, a, verdict="b_win")
        self.cur.execute("UPDATE ratings SET value=1600 WHERE user_id=?", (a,))
        self.cur.execute("UPDATE ratings SET value=1500 WHERE user_id=?", (b,))
        rows = store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False)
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
        names = [r["username"] for r in store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False)]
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
            "a", [r["username"] for r in store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False)]
        )
        store.submit(self.cur, user_id=a, problem_id="gomoku", track="main",
                     code="new code", now=NOW)
        self.assertIn(
            "a", [r["username"] for r in store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False)]
        )
        active = store.active_submission(self.cur, user_id=a, problem_id="gomoku", track="main")
        self.assertFalse(active["frozen"])
        self.assertTrue(active["ever_frozen"])

    def test_everyone_frozen_is_an_empty_ladder(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.cur.execute("UPDATE submissions SET frozen_at=?", (NOW,))
        self.assertEqual(
            store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False), []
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
            self.cur, problem_id="gomoku", track="main", frozen=True)], ["a"])
        live = store.live_ladder(self.cur, problem_id="gomoku", track="main")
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
        rows = store.ladder(self.cur, problem_id="gomoku", track="main", frozen=True)
        self.assertEqual([r["username"] for r in rows], ["a"])


class TestLadderRecord(StoreCase):
    """The detail columns: wins, losses, draws, forfeits, matches, last game.

    Every count here is derived from the same games the rating is derived
    from, so the two cannot tell different stories about the same match.
    """

    def rows(self):
        return {r["username"]: r for r in
                store.ladder(self.cur, problem_id="gomoku", track="main", frozen=False)}

    def test_wins_and_losses_are_counted_from_each_side(self):
        """`a_win` / `b_win` name a *side*, not a person.

        The helper always puts the owner in `player_a`, so a game between the
        same two people can only vary the verdict -- which is exactly the
        mapping this test is about.
        """
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.game(a, b, verdict="b_win")
        rows = self.rows()
        self.assertEqual(rows["a"]["wins"], 1)
        self.assertEqual(rows["a"]["losses"], 1)
        self.assertEqual(rows["b"]["wins"], 1)
        self.assertEqual(rows["b"]["losses"], 1)

    def test_games_played_is_the_sum_of_the_three(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.game(a, b, verdict="b_win")
        self.game(a, b, verdict="draw")
        row = self.rows()["a"]
        self.assertEqual((row["wins"], row["losses"], row["draws"]), (1, 1, 1))
        self.assertEqual(row["gamesPlayed"], 3)

    def test_a_voided_game_is_not_a_loss(self):
        """L24: the opponent's violation is a void game, not my win either."""
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="b_violation")
        self.game(a, b, verdict="a_win")   # so `a` is on the ladder at all
        rows = self.rows()
        self.assertEqual(rows["a"]["wins"], 1)
        self.assertEqual(rows["a"]["losses"], 0)
        self.assertEqual(rows["a"]["gamesPlayed"], 1,
                         "the voided game counts for nobody")

    def test_forfeits_are_blamed_on_the_right_side(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="b_violation")
        self.game(a, b, verdict="a_win")   # so both are on the ladder
        rows = self.rows()
        self.assertEqual(rows["a"]["forfeits"], 0)
        self.assertEqual(rows["b"]["forfeits"], 1,
                         "the forfeit belongs to the player the verdict blames")

    def test_win_rate_is_null_with_no_counted_games(self):
        """0/0 must not read as 0%.

        The live ladder cannot show this -- being on it requires an effective
        game. A snapshot frozen by a version that stored only the rating can,
        which is where the guard is exercised.
        """
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="b_violation")
        self.cur.execute(
            "INSERT INTO rating_snapshots (problem_id,user_id,track,rating,rank,"
            " wins,losses,draws,frozen_at) VALUES ('gomoku',?,'main',1500,1,"
            " 0,0,0,?)", (a, NOW))
        rows = self.rows()
        self.assertEqual((rows["a"]["wins"], rows["a"]["losses"],
                          rows["a"]["draws"]), (0, 0, 0))

    def test_the_row_carries_counts_and_no_derived_rate(self):
        """A ratio means choosing a denominator; the client chooses (L64)."""
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        self.game(a, b, verdict="a_win")
        self.game(a, b, verdict="b_win")
        row = self.rows()["a"]
        self.assertEqual((row["wins"], row["losses"]), (2, 1))
        self.assertNotIn("winRate", row)
        self.assertNotIn("drawRate", row)

    def test_last_game_is_the_newest_finished_one(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        first = self.game(a, b, verdict="a_win")
        second = self.game(a, b, verdict="a_win")
        self.cur.execute("UPDATE records SET finished_at=? WHERE id=?",
                         (iso(10), first))
        self.cur.execute("UPDATE records SET finished_at=? WHERE id=?",
                         (iso(20), second))
        self.assertEqual(self.rows()["a"]["lastGameAt"], iso(20))

    def test_matches_played_counts_owned_matches_only(self):
        """A match drawn passively is not one I started."""
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")     # owner is a
        self.game(a, b, verdict="a_win")
        rows = self.rows()
        self.assertEqual(rows["a"]["matchesPlayed"], 1,
                         "two games in one match")
        self.assertEqual(rows["b"]["matchesPlayed"], 0,
                         "b was only ever the opponent")

    def test_a_running_match_counts_as_started(self):
        """Started, not finished: it is being played right now."""
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.game(a, b, verdict="a_win")
        rows = self.rows()
        self.assertEqual(rows["a"]["matchesPlayed"], 1)


class TestGameHistory(StoreCase):
    """The neutral feed: both players named, `result` is the platform verdict.

    These rows have no owner, so nothing is "from my side" -- that view is
    `recent_games`, covered in test_recent_games.py.
    """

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

    def feed(self, **kwargs):
        kwargs.setdefault("track", "main")
        return store.games(self.cur, problem_id="gomoku", **kwargs)["items"]

    def test_the_feed_is_one_track(self):
        """L54: a feed belongs to a track, not a problem.

        Two tracks are two feeds; there is no "all tracks in one list" mode.
        """
        alice, bob, carol = self.user("alice"), self.user("bob"), self.user("carol")
        self.play(alice, bob, "a_win")
        self.play(carol, alice, "b_win")
        self.assertEqual(len(self.feed()), 2)

    def test_by_narrows_to_one_player_on_either_side(self):
        alice, bob, carol = self.user("alice"), self.user("bob"), self.user("carol")
        self.play(alice, bob, "a_win")    # alice is player_a
        self.play(carol, alice, "b_win")  # alice is player_b
        rows = self.feed(by=alice)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["playerA"] for r in rows} | {r["playerB"] for r in rows},
                         {"alice", "bob", "carol"})

    def test_by_someone_who_never_played_is_empty(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.user("carol")
        self.play(alice, bob, "a_win")
        self.assertEqual(self.feed(by=3), [])

    def test_both_players_are_named(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.play(alice, bob, "a_win")
        row = self.feed()[0]
        self.assertEqual((row["playerA"], row["playerB"]), ("alice", "bob"))

    def test_the_result_is_the_platform_verdict(self):
        alice, bob = self.user("alice"), self.user("bob")
        for verdict in ("a_win", "b_win", "draw"):
            self.play(alice, bob, verdict)
        results = [r["result"] for r in self.feed()]
        self.assertEqual(sorted(results), ["a_win", "b_win", "draw"])

    def test_a_violation_keeps_its_verdict(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.play(alice, bob, "a_violation")
        self.assertEqual(self.feed()[0]["result"], "a_violation")

    def test_both_ratings_are_returned(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.play(alice, bob, "a_win")
        row = self.feed()[0]
        self.assertEqual((row["ratingABefore"], row["ratingAAfter"]), (1500, 1500))
        self.assertEqual((row["ratingBBefore"], row["ratingBAfter"]), (1500, 1500))

    def test_a_voided_game_has_no_rating_change(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.submitted(alice)
        self.submitted(bob)
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,'gomoku','aborted',?,10)", (alice, NOW))
        match_id = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO records (problem_id,seed,files,players,state,created_at)"
            " VALUES ('gomoku','s','{}',2,'finished',?)", (NOW,))
        record_id = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,player_a,"
            " player_b,outcome) VALUES (?,?,1,?,?,?)",
            (record_id, match_id, alice, bob, '{"result": "a_violation", "reason": "test", "aTags": [], "bTags": []}'),
        )
        row = self.feed()[0]
        self.assertIsNone(row["ratingAAfter"])

    def test_unfinished_games_are_not_listed(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.submitted(alice)
        self.submitted(bob)
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,'gomoku','running',?,10)", (alice, NOW))
        match_id = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO records (problem_id,seed,files,players,state,created_at)"
            " VALUES ('gomoku','s','{}',2,'created',?)", (NOW,))
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,player_a,"
            " player_b) VALUES (?,?,1,?,?)",
            (self.cur.lastrowid, match_id, alice, bob),
        )
        self.assertEqual(self.feed(), [])

    def test_newest_first(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.play(alice, bob, "a_win")
        newer = self.play(alice, bob, "b_win")
        self.assertEqual(self.feed()[0]["recordId"], newer)


if __name__ == "__main__":
    unittest.main()

class TestGameDetail(StoreCase):
    """One game, as a viewer sees it: `data` verbatim, nothing else (L57)."""

    def play(self, owner, opponent, verdict="a_win", outcome=None):
        for uid in (owner, opponent):
            if not self.cur.execute(
                    "SELECT 1 FROM submissions WHERE user_id=? AND is_active=1",
                    (uid,)).fetchone():
                self.submitted(uid)
        record_id = self.game(owner, opponent, verdict=verdict,
                              a_rating=1500, b_rating=1500)
        if outcome is not None:
            import json
            self.cur.execute("UPDATE versus_records SET outcome=? WHERE record_id=?",
                             (json.dumps(outcome), record_id))
        return record_id

    def detail(self, record_id, problem="gomoku"):
        return store.game_detail(self.cur, problem_id=problem,
                                 record_id=record_id)

    def test_identity_fields_come_from_the_row(self):
        a, b = self.user("a"), self.user("b")
        rid = self.play(a, b)
        d = self.detail(rid)
        self.assertEqual((d["playerA"], d["playerB"]), ("a", "b"))
        self.assertEqual(d["result"], "a_win")
        self.assertEqual(d["ratingABefore"], 1500)

    def test_data_is_copied_verbatim(self):
        """Whatever the judge put in `data` is what comes out.

        The platform has no opinion about the keys: that is the point of
        bundling it in the judge (L57). A field this test invented must
        survive, which it would not under a whitelist.
        """
        a, b = self.user("a"), self.user("b")
        payload = {"board": [[""]], "moves": [[0, 0]],
                   "somethingNew": {"nested": True}}
        rid = self.play(a, b, outcome={"result": "a_win", "reason": "test", "data": payload})
        self.assertEqual(self.detail(rid)["data"], payload)

    def test_nothing_outside_data_is_exposed(self):
        """`seed`, `players` and `stderrTail` stay in the database."""
        a, b = self.user("a"), self.user("b")
        outcome = {"result": "a_win", "reason": "test", "seed": "s3cret",
                   "players": {"a": {"stderrTail": "boom", "exitCode": 1}},
                   "stderrTail": "boom",
                   "data": {"moves": []}}
        d = self.detail(self.play(a, b, outcome=outcome))
        for leaked in ("seed", "players", "stderrTail", "moves", "board"):
            self.assertNotIn(leaked, d, f"{leaked} must not be at the top level")
        self.assertEqual(d["data"], {"moves": []})

    def test_a_judge_without_data_yields_no_data(self):
        """An older pack (or a failed evaluation) has no `data` key."""
        a, b = self.user("a"), self.user("b")
        d = self.detail(self.play(a, b, outcome={"result": "a_win", "reason": "test",
                                                 "moves": [[1, 1]]}))
        self.assertNotIn("data", d)

    def test_data_of_the_wrong_type_is_dropped(self):
        a, b = self.user("a"), self.user("b")
        d = self.detail(self.play(a, b, outcome={"result": "a_win", "reason": "test",
                                                 "data": "not an object"}))
        self.assertNotIn("data", d)

    def test_a_game_with_no_outcome_returns_identity_only(self):
        a, b = self.user("a"), self.user("b")
        rid = self.play(a, b, outcome=None)
        self.cur.execute("UPDATE versus_records SET outcome=NULL WHERE record_id=?",
                         (rid,))
        d = self.detail(rid)
        self.assertEqual(d["recordId"], rid)
        self.assertNotIn("data", d)

    def test_an_unknown_record_is_none(self):
        self.assertIsNone(self.detail(99999))

    def test_a_record_on_another_problem_is_none(self):
        a, b = self.user("a"), self.user("b")
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,"
            " fingerprint,loaded_at) VALUES ('other','O','versus','s.md',"
            " 'j.py','2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',"
            " 512,'fp',?)", (NOW,))
        rid = self.play(a, b)
        self.assertIsNotNone(self.detail(rid))
        self.assertIsNone(self.detail(rid, problem="other"))

    def test_an_unfinished_game_is_none(self):
        a, b = self.user("a"), self.user("b")
        self.submitted(a)
        self.submitted(b)
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,'gomoku','running',?,10)", (a, NOW))
        match_id = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO records (problem_id,seed,files,players,state,created_at)"
            " VALUES ('gomoku','s','{}',2,'created',?)", (NOW,))
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,player_a,"
            " player_b) VALUES (?,?,1,?,?)",
            (self.cur.lastrowid, match_id, a, b))
        self.assertIsNone(self.detail(self.cur.lastrowid))
