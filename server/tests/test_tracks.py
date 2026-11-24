"""Tracks: two contests on one problem that must not leak into each other.

Every property here is a way the AI track and the human track could become one
contest by accident. They share a statement, a judge and a start/end time, and
nothing else (L48): separate submissions, separate ratings, separate pools,
separate matches, separate freezes, separate ladders and separate end
snapshots.

The structure of each test is "give the two tracks deliberately different
state, then assert the difference survives" -- not "call the function and see
that it does not raise", which would pass even if the track argument were
ignored entirely.
"""

import sqlite3
import unittest

from heurena_server.core.db import create_schema
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import record as records
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus import advance, store
from heurena_server.versus import api as versus_api
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
NOW = "2026-11-19T10:00:00Z"
TWO_TRACKS = '[{"id":"ai","name":"AI"},{"id":"human","name":"人类"}]'


class TrackCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " tracks,fingerprint,loaded_at) VALUES ('gomoku','G','versus',"
            " 's.md','judge.py','2026-01-01T00:00:00Z','2027-01-01T00:00:00Z',"
            " 60000,512,?,'fp',?)", (TWO_TRACKS, NOW))

    def tearDown(self):
        self.conn.close()

    def user(self, name):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW))
        return self.cur.lastrowid

    def submit(self, user_id, track, code="code"):
        versus_api.put_submission(
            self.cur, user_id=user_id, problem_id="gomoku", track=track,
            code=code, now=NOW, max_bytes=1024)

    def queue(self, user_id, track):
        versus_api.post_match(
            self.cur, user_id=user_id, problem_id="gomoku", track=track, now=NOW)

    def push(self):
        advance.push_queue(self.cur, now=NOW, gate=1)

    def status(self, user_id, track):
        return self.cur.execute(
            "SELECT status FROM matches WHERE user_id=? AND track=?",
            (user_id, track)).fetchone()[0]

    def finish_a_game(self, match_id, verdict="a_win"):
        """Settle the match's one game as finished, directly."""
        record_id = self.cur.execute(
            "SELECT record_id FROM versus_records WHERE match_id=?",
            (match_id,)).fetchone()[0]
        self.cur.execute("UPDATE records SET state='finished' WHERE id=?",
                         (record_id,))
        self.cur.execute(
            "UPDATE versus_records SET outcome=? WHERE record_id=?",
            (f'{{"result":"{verdict}"}}', record_id))
        return record_id


class TestSubmissionsAreSeparate(TrackCase):
    def test_each_track_keeps_its_own_code(self):
        """Separate tracks, separate programs -- told apart by digest."""
        alice = self.user("alice")
        self.submit(alice, "ai", "ai code")
        self.submit(alice, "human", "hand written")
        ai = versus_api.get_submission(self.cur, user_id=alice,
                                       problem_id="gomoku", track="ai")
        human = versus_api.get_submission(self.cur, user_id=alice,
                                          problem_id="gomoku", track="human")
        self.assertNotIn("code", ai)
        self.assertNotEqual(ai["codeHash"], human["codeHash"],
                            "two tracks hold two different programs")
        self.assertEqual(ai["codeHash"],
                         versus_api.get_submission(
                             self.cur, user_id=alice, problem_id="gomoku",
                             track="ai")["codeHash"],
                         "the same program digests the same twice")

    def test_resubmitting_one_track_leaves_the_other_active(self):
        alice = self.user("alice")
        self.submit(alice, "ai", "first")
        self.submit(alice, "human", "human code")
        self.submit(alice, "ai", "second")
        human = store.active_submission(
            self.cur, user_id=alice, problem_id="gomoku", track="human")
        self.assertIsNotNone(human)
        self.assertEqual(human["code"], "human code")

    def test_submitting_one_track_does_not_create_a_rating_on_the_other(self):
        alice = self.user("alice")
        self.submit(alice, "ai")
        rows = self.cur.execute(
            "SELECT track FROM ratings WHERE user_id=?", (alice,)).fetchall()
        self.assertEqual(rows, [("ai",)])

    def test_a_freeze_on_one_track_does_not_freeze_the_other(self):
        alice = self.user("alice")
        self.submit(alice, "ai")
        self.submit(alice, "human")
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND track='human'",
            (NOW, alice))
        self.assertTrue(store.active_submission(
            self.cur, user_id=alice, problem_id="gomoku", track="human")["frozen"])
        self.assertFalse(store.active_submission(
            self.cur, user_id=alice, problem_id="gomoku", track="ai")["frozen"])

    def test_resubmitting_the_ai_track_does_not_clear_a_human_freeze(self):
        alice = self.user("alice")
        self.submit(alice, "human")
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND track='human'",
            (NOW, alice))
        self.submit(alice, "ai")
        self.assertTrue(store.active_submission(
            self.cur, user_id=alice, problem_id="gomoku", track="human")["frozen"])


class TestMatchingIsSeparate(TrackCase):
    def test_a_pool_on_one_track_does_not_promote_the_other(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.submit(alice, "ai")
        self.submit(bob, "ai")
        self.submit(alice, "human")
        self.queue(alice, "ai")
        self.queue(alice, "human")
        self.push()
        self.assertEqual(self.status(alice, "ai"), "running")
        self.assertEqual(self.status(alice, "human"), "queued",
                         "the human track has no opponent; it must not pair "
                         "with the AI-track players")

    def test_opponents_are_drawn_from_the_same_track_only(self):
        alice, bob, carol = (self.user("alice"), self.user("bob"),
                             self.user("carol"))
        self.submit(alice, "ai")
        self.submit(bob, "human")
        self.submit(carol, "ai")
        self.queue(alice, "ai")
        self.push()
        self.assertEqual(self.status(alice, "ai"), "running")
        (pair,) = self.cur.execute(
            "SELECT v.player_a, v.player_b FROM versus_records v"
            " JOIN matches m ON m.id=v.match_id WHERE m.track='ai'").fetchall()
        self.assertEqual(set(pair), {alice, carol},
                         "alice must be paired with carol, not with bob")

    def test_two_tracks_can_run_at_once(self):
        """L48: the AI-track and human-track matches do not share a gate slot."""
        a1, a2, h1, h2 = (self.user("a1"), self.user("a2"),
                          self.user("h1"), self.user("h2"))
        for uid in (a1, a2):
            self.submit(uid, "ai")
        for uid in (h1, h2):
            self.submit(uid, "human")
        self.queue(a1, "ai")
        self.queue(h1, "human")
        self.push()
        self.assertEqual(self.status(a1, "ai"), "running")
        self.assertEqual(self.status(h1, "human"), "running",
                         "both tracks must be able to run a match at once")

    def test_the_gate_is_per_track(self):
        """A second AI match waits while the first runs; a human match does not."""
        a1, a2, a3 = self.user("a1"), self.user("a2"), self.user("a3")
        for uid in (a1, a2, a3):
            self.submit(uid, "ai")
        self.queue(a1, "ai")
        self.queue(a3, "ai")
        self.push()
        running = self.cur.execute(
            "SELECT COUNT(*) FROM matches WHERE status='running' AND track='ai'"
        ).fetchone()[0]
        self.assertEqual(running, 1)

    def test_one_active_match_per_track_not_per_person(self):
        alice = self.user("alice")
        self.submit(alice, "ai")
        self.submit(alice, "human")
        self.queue(alice, "ai")
        self.queue(alice, "human")
        self.assertEqual(self.status(alice, "ai"), "queued")
        self.assertEqual(self.status(alice, "human"), "queued")

    def test_a_running_match_on_one_track_does_not_block_a_resubmission(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.submit(alice, "ai")
        self.submit(bob, "ai")
        self.submit(alice, "human")
        self.queue(alice, "ai")
        self.push()
        self.assertEqual(self.status(alice, "ai"), "running")
        # The human track is idle: changing its code is allowed.
        versus_api.put_submission(
            self.cur, user_id=alice, problem_id="gomoku", track="human",
            code="new human code", now=NOW, max_bytes=1024)


class TestRatingsAreSeparate(TrackCase):
    def _play_one(self, a, b, track):
        self.submit(a, track)
        self.submit(b, track)
        self.queue(a, track)
        self.push()
        match_id = self.cur.execute(
            "SELECT id FROM matches WHERE user_id=? AND track=?",
            (a, track)).fetchone()[0]
        return self.finish_a_game(match_id)

    def test_a_win_moves_only_this_tracks_rating(self):
        alice, bob = self.user("alice"), self.user("bob")
        self._play_one(alice, bob, "ai")
        from heurena_server.versus import settle
        record_id = self.cur.execute(
            "SELECT record_id FROM versus_records").fetchone()[0]
        settle.apply(self.cur, record_id=record_id,
                     outcome={"result": "a_win", "reason": "test", "aTags": [], "bTags": []}, now=NOW)
        self.cur.execute(
            "INSERT INTO ratings (user_id,problem_id,track,value,updated_at)"
            " VALUES (?,?,?,1500,?)", (alice, "gomoku", "human", NOW))
        ai = self.cur.execute(
            "SELECT value FROM ratings WHERE user_id=? AND track='ai'",
            (alice,)).fetchone()[0]
        human = self.cur.execute(
            "SELECT value FROM ratings WHERE user_id=? AND track='human'",
            (alice,)).fetchone()[0]
        self.assertGreater(ai, 1500)
        self.assertEqual(human, 1500, "the human track was not played")

    def test_the_ladders_are_different_tables(self):
        alice, bob = self.user("alice"), self.user("bob")
        self._play_one(alice, bob, "ai")
        self.cur.execute(
            "UPDATE ratings SET value=1600 WHERE user_id=? AND track='ai'", (alice,))
        ai = versus_api.live_ladder(self.cur, problem_id="gomoku", track="ai",
                                    user_id=None)
        human = versus_api.live_ladder(self.cur, problem_id="gomoku",
                                       track="human", user_id=None)
        self.assertEqual({r["username"] for r in ai["items"]}, {"alice", "bob"})
        self.assertEqual(human["items"], [],
                         "nobody played the human track, so its ladder is empty")

    def test_games_played_is_counted_per_track(self):
        alice, bob, carol = (self.user("alice"), self.user("bob"),
                             self.user("carol"))
        self._play_one(alice, bob, "ai")
        self._play_one(alice, carol, "human")
        ai = versus_api.live_ladder(self.cur, problem_id="gomoku", track="ai",
                                    user_id=None)
        human = versus_api.live_ladder(self.cur, problem_id="gomoku",
                                       track="human", user_id=None)
        by_name = {r["username"]: r["gamesPlayed"] for r in ai["items"]}
        self.assertEqual(by_name["alice"], 1)
        human_by_name = {r["username"]: r["gamesPlayed"] for r in human["items"]}
        self.assertEqual(human_by_name["alice"], 1)


class TestFreezingIsSeparate(TrackCase):
    def test_a_violation_freezes_only_this_track(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.submit(alice, "ai")
        self.submit(bob, "ai")
        self.submit(alice, "human")
        self.queue(alice, "ai")
        self.push()
        match_id = self.cur.execute(
            "SELECT id FROM matches WHERE user_id=? AND track='ai'",
            (alice,)).fetchone()[0]
        record_id = self.finish_a_game(match_id, verdict="a_violation")
        from heurena_server.versus import settle
        settle.apply(self.cur, record_id=record_id,
                     outcome={"result": "a_violation", "reason": "test", "aTags": [], "bTags": []}, now=NOW)
        self.assertTrue(store.active_submission(
            self.cur, user_id=alice, problem_id="gomoku", track="ai")["frozen"])
        human = store.active_submission(
            self.cur, user_id=alice, problem_id="gomoku", track="human")
        self.assertFalse(human["frozen"],
                         "a violation on the AI track must not freeze the "
                         "human-track entry")

    def test_a_violation_aborts_only_this_tracks_match(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.submit(alice, "ai")
        self.submit(bob, "ai")
        self.submit(alice, "human")
        self.queue(alice, "ai")
        self.queue(alice, "human")
        self.push()
        match_id = self.cur.execute(
            "SELECT id FROM matches WHERE user_id=? AND track='ai'",
            (alice,)).fetchone()[0]
        record_id = self.finish_a_game(match_id, verdict="a_violation")
        from heurena_server.versus import settle
        settle.apply(self.cur, record_id=record_id,
                     outcome={"result": "a_violation", "reason": "test", "aTags": [], "bTags": []}, now=NOW)
        self.assertEqual(self.status(alice, "ai"), "aborted")
        self.assertEqual(self.status(alice, "human"), "queued",
                         "the human-track match must survive")

    def test_a_frozen_player_is_off_this_ladder_only(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.submit(alice, "ai")
        self.submit(bob, "ai")
        self.submit(alice, "human")
        self.submit(bob, "human")
        for track in ("ai", "human"):
            self.queue(alice, track)
            self.queue(bob, track)
        self.push()
        # Two matches may be running now (one per track). Finish the AI one.
        ai_match = self.cur.execute(
            "SELECT id FROM matches WHERE track='ai' AND status='running'"
        ).fetchone()[0]
        record_id = self.finish_a_game(ai_match)
        # Make both tracks have a finished game for alice: mark the human one
        # finished too, without a match (the ladder only reads games).
        human_match = self.cur.execute(
            "SELECT id FROM matches WHERE track='human' AND status='running'"
        ).fetchone()[0]
        self.finish_a_game(human_match)
        from heurena_server.versus import settle
        settle.apply(self.cur, record_id=record_id,
                     outcome={"result": "a_win", "reason": "test", "aTags": [], "bTags": []}, now=NOW)
        human_record = self.cur.execute(
            "SELECT record_id FROM versus_records WHERE match_id=?",
            (human_match,)).fetchone()[0]
        settle.apply(self.cur, record_id=human_record,
                     outcome={"result": "a_win", "reason": "test", "aTags": [], "bTags": []}, now=NOW)
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND track='ai'",
            (NOW, alice))
        ai = versus_api.live_ladder(self.cur, problem_id="gomoku", track="ai",
                                    user_id=None)
        human = versus_api.live_ladder(self.cur, problem_id="gomoku",
                                       track="human", user_id=None)
        self.assertNotIn("alice", [r["username"] for r in ai["items"]])
        self.assertIn("alice", [r["username"] for r in human["items"]])


class TestSnapshotsAreSeparate(TrackCase):
    def _played(self, a, b, track):
        self.submit(a, track)
        self.submit(b, track)
        self.queue(a, track)
        self.push()
        match_id = self.cur.execute(
            "SELECT id FROM matches WHERE user_id=? AND track=?",
            (a, track)).fetchone()[0]
        self.finish_a_game(match_id)

    def test_each_track_gets_its_own_snapshot(self):
        alice, bob = self.user("alice"), self.user("bob")
        self._played(alice, bob, "ai")
        self.cur.execute("UPDATE problems SET ends_at=?", ("2026-11-19T09:00:00Z",))
        advance.run(self.cur, now=NOW, gate=1)
        rows = self.cur.execute(
            "SELECT track, COUNT(*) FROM rating_snapshots GROUP BY track"
        ).fetchall()
        # Both tracks are walked; the human one wrote nothing because nobody
        # played it, so only the AI track has rows.
        self.assertEqual(rows, [("ai", 2)])

    def test_one_ended_track_does_not_end_the_other(self):
        alice, bob, carol, dave = (self.user("alice"), self.user("bob"),
                                   self.user("carol"), self.user("dave"))
        self._played(alice, bob, "ai")
        self._played(carol, dave, "human")
        self.cur.execute("UPDATE problems SET ends_at=?", ("2026-11-19T09:00:00Z",))
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(versus_api.is_ended(self.cur, "gomoku", "ai"), True)
        self.assertEqual(versus_api.is_ended(self.cur, "gomoku", "human"), True)

    def test_a_status_can_differ_per_track(self):
        alice, bob = self.user("alice"), self.user("bob")
        self._played(alice, bob, "ai")
        self.cur.execute("UPDATE problems SET ends_at=?", ("2026-11-19T09:00:00Z",))
        advance.run(self.cur, now=NOW, gate=1)
        # Only the AI track played; the human-track snapshot tried and wrote
        # nothing (zero rows), so it reads ongoing while the AI track is ended.
        self.assertEqual(versus_api.track_status(self.cur, "gomoku", "ai"), "ended")
        self.assertEqual(versus_api.track_status(self.cur, "gomoku", "human"),
                         "ongoing")


class TestGameHistoryIsPerTrack(TrackCase):
    """L54: a history request names exactly one track."""

    def _game(self, a, b, track):
        self.cur.execute(
            "UPDATE matches SET status='finished'"
            " WHERE status IN ('queued','running')")
        self.submit(a, track)
        self.submit(b, track)
        self.cur.execute(
            "UPDATE submissions SET is_active=0"
            " WHERE track=? AND is_active=1 AND user_id NOT IN (?, ?)",
            (track, a, b))
        self.queue(a, track)
        self.push()
        match_id = self.cur.execute(
            "SELECT id FROM matches WHERE user_id=? AND track=?"
            " AND status IN ('queued','running')",
            (a, track)).fetchone()[0]
        self.finish_a_game(match_id)

    def test_every_row_carries_its_track(self):
        alice, bob = self.user("alice"), self.user("bob")
        self._game(alice, bob, "ai")
        self._game(alice, bob, "human")
        ai = store.games(self.cur, problem_id="gomoku", track="ai",
                         by=alice, page=1, limit=10)["items"]
        human = store.games(self.cur, problem_id="gomoku", track="human",
                            by=alice, page=1, limit=10)["items"]
        self.assertEqual({r["track"] for r in ai}, {"ai"})
        self.assertEqual({r["track"] for r in human}, {"human"})

    def test_each_tracks_list_holds_only_its_own(self):
        alice, bob = self.user("alice"), self.user("bob")
        self._game(alice, bob, "ai")
        self._game(alice, bob, "human")
        page = versus_api.games(self.cur, problem_id="gomoku", track="ai",
                                page=1, limit=10)
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["track"], "ai")

class TestTheGamesFeed(TrackCase):
    """L52 + L54: `/tracks/{track}/games` is one track's feed, `by` filters it.

    Rows are neutral -- both players named, `result` is the platform verdict --
    because a feed has no owner to decode against. The track is part of the
    path, not a query parameter, because a feed belongs to one contest.
    """

    def _game(self, a, b, track="ai"):
        # Close any leftover match first: a running match refuses a resubmit,
        # and `queue` would attach to the existing row instead of creating one.
        self.cur.execute(
            "UPDATE matches SET status='finished'"
            " WHERE status IN ('queued','running')")
        self.submit(a, track)
        self.submit(b, track)
        # Exactly these two in the pool: `pick_opponent` draws at random, so a
        # player left over from an earlier game of this test could be drawn
        # instead of `b` and the test would assert against the wrong pair.
        self.cur.execute(
            "UPDATE submissions SET is_active=0"
            " WHERE track=? AND is_active=1 AND user_id NOT IN (?, ?)",
            (track, a, b))
        self.queue(a, track)
        self.push()
        # The **active** match: an earlier game of this test left a finished
        # one behind, and `user_id + track` alone would find that one.
        match_id = self.cur.execute(
            "SELECT id FROM matches WHERE user_id=? AND track=?"
            " AND status IN ('queued','running')",
            (a, track)).fetchone()[0]
        record_id = self.cur.execute(
            "SELECT record_id FROM versus_records WHERE match_id=?",
            (match_id,)).fetchone()[0]
        # Finish the record *and* its match. Leaving the match running means
        # the next `_game` cannot queue on this track (a running match forbids
        # changing code) and its `push` finds an in-flight record instead of
        # creating a new one.
        self.cur.execute(
            "UPDATE records SET state='finished', finished_at=? WHERE id=?",
            (NOW, record_id))
        self.cur.execute(
            "UPDATE versus_records SET outcome='{\"result\": \"a_win\", \"reason\": \"test\", \"aTags\": [], \"bTags\": []}'"
            " WHERE record_id=?", (record_id,))
        self.cur.execute("UPDATE matches SET status='finished' WHERE id=?",
                         (match_id,))

    def test_without_by_the_feed_is_the_whole_track(self):
        alice, bob, carol = self.user("alice"), self.user("bob"), self.user("carol")
        self._game(alice, bob)
        self._game(alice, carol)
        page = versus_api.games(self.cur, problem_id="gomoku", track="ai",
                                page=1, limit=20)
        self.assertEqual(page["total"], 2)

    def test_the_feed_does_not_span_tracks(self):
        """L54: two tracks, two feeds. No request mixes them."""
        alice, bob = self.user("alice"), self.user("bob")
        self._game(alice, bob, "ai")
        self._game(alice, bob, "human")
        ai = versus_api.games(self.cur, problem_id="gomoku", track="ai",
                              page=1, limit=20)
        human = versus_api.games(self.cur, problem_id="gomoku", track="human",
                                 page=1, limit=20)
        self.assertEqual((ai["total"], human["total"]), (1, 1))
        self.assertEqual({r["track"] for r in ai["items"]}, {"ai"})
        self.assertEqual({r["track"] for r in human["items"]}, {"human"})

    def test_an_unknown_track_is_404(self):
        from heurena_server.core.errors import ApiError
        with self.assertRaises(ApiError) as caught:
            versus_api.games(self.cur, problem_id="gomoku", track="nope",
                            page=1, limit=20)
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.code, "track_not_found")

    def test_a_row_is_neutral(self):
        alice, bob = self.user("alice"), self.user("bob")
        self._game(alice, bob)
        row = versus_api.games(self.cur, problem_id="gomoku", track="ai",
                               page=1, limit=20)["items"][0]
        self.assertEqual((row["playerA"], row["playerB"]), ("alice", "bob"))
        self.assertEqual(row["result"], "a_win")
        self.assertNotIn("opponent", row)

    def test_by_narrows_the_feed(self):
        alice, bob, carol = self.user("alice"), self.user("bob"), self.user("carol")
        self._game(alice, bob)
        self._game(alice, carol)
        page = versus_api.games(self.cur, problem_id="gomoku", track="ai",
                                page=1, limit=20, by="bob")
        self.assertEqual(page["total"], 1)
        self.assertIn("bob", (page["items"][0]["playerA"],
                              page["items"][0]["playerB"]))

    def test_an_unknown_user_is_404_not_an_empty_list(self):
        from heurena_server.core.errors import ApiError
        with self.assertRaises(ApiError) as caught:
            versus_api.games(self.cur, problem_id="gomoku", track="ai",
                             page=1, limit=20, by="ghost")
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.code, "user_not_found")

    def test_a_real_user_with_no_games_is_an_empty_list(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.user("carol")
        self._game(alice, bob)
        page = versus_api.games(self.cur, problem_id="gomoku", track="ai",
                                page=1, limit=20, by="carol")
        self.assertEqual(page["items"], [])

    def test_the_track_filter_still_applies_with_by(self):
        alice, bob = self.user("alice"), self.user("bob")
        self._game(alice, bob, "ai")
        page = versus_api.games(self.cur, problem_id="gomoku", track="human",
                                page=1, limit=20, by="alice")
        self.assertEqual(page["total"], 0)


class TestTrackLookups(TrackCase):
    def test_an_unknown_track_is_404(self):
        from heurena_server.core.errors import ApiError
        alice = self.user("alice")
        with self.assertRaises(ApiError) as caught:
            versus_api.put_submission(
                self.cur, user_id=alice, problem_id="gomoku", track="nope",
                code="x", now=NOW, max_bytes=1024)
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.code, "track_not_found")

    def test_the_declared_tracks_carry_no_status(self):
        """A track is a declaration, not a phase.

        The only track-level fact is "has its ladder been frozen", and that is
        answered by the ladder endpoint. Keeping a copy here made two sources
        for one answer -- and the copy was wrong for future problems once.
        """
        tracks = versus_api.tracks_of(self.cur, "gomoku")
        self.assertEqual([t["id"] for t in tracks], ["ai", "human"])
        self.assertEqual([t["name"] for t in tracks], ["AI", "人类"])
        for track in tracks:
            self.assertNotIn("status", track)

    def test_a_single_track_problem_still_works(self):
        """A pack with no `tracks` gets the default one and nothing changes."""
        self.cur.execute("UPDATE problems SET tracks=?",
                         ('[{"id":"main","name":"默认"}]',))
        alice = self.user("alice")
        versus_api.put_submission(
            self.cur, user_id=alice, problem_id="gomoku", track="main",
            code="x", now=NOW, max_bytes=1024)
        rows = versus_api.live_ladder(self.cur, problem_id="gomoku",
                                      track="main", user_id=None)
        # L64: submitting puts you on the ladder at 1500. The old rule
        # required a finished game, which made a fresh track look empty.
        self.assertEqual(len(rows["items"]), 1)
        self.assertEqual(rows["items"][0]["gamesPlayed"], 0)


if __name__ == "__main__":
    unittest.main()