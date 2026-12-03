"""Advancing matches: promoting from the queue, starting games, freezing ladders.

Called once a second from the scheduler, inside its transaction. Everything here
answers a question about state that is already in the database; nothing waits on
anything.

The tests drive `advance` with an explicit `now`, so time is data rather than
something the test has to sleep through.
"""

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from heurena_server.core.db import create_schema
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
from heurena_server.dispatch import record as rec
from heurena_server.versus import advance

NOW = "2026-11-19T10:00:00Z"


def iso(seconds: int) -> str:
    base = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class VersusCase(unittest.TestCase):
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

    def user(self, name, submitted_at=None):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW),
        )
        uid = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO submissions (user_id,problem_id,code,submitted_at)"
            " VALUES (?,?,?,?)",
            (uid, "gomoku", "code", submitted_at or NOW),
        )
        self.cur.execute(
            "INSERT INTO ratings (user_id,problem_id,value,updated_at)"
            " VALUES (?,?,1500,?)",
            (uid, "gomoku", NOW),
        )
        return uid

    def match(self, user_id, *, status="queued", queued_at=None, target=10):
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,?,?,?,?)",
            (user_id, "gomoku", status, queued_at or NOW, target),
        )
        return self.cur.lastrowid

    def status_of(self, match_id):
        return self.cur.execute(
            "SELECT status FROM matches WHERE id=?", (match_id,)
        ).fetchone()[0]

    def records_of(self, match_id):
        return self.cur.execute(
            "SELECT record_id FROM versus_records WHERE match_id=?", (match_id,)
        ).fetchall()


class TestPromotion(VersusCase):
    def test_a_lone_player_is_not_promoted(self):
        # The pool has only himself: the match waits, and does not hold the gate.
        alice = self.user("alice")
        m = self.match(alice)
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(m), "queued")

    def test_with_an_opponent_available_it_runs(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice)
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(m), "running")

    def test_the_gate_limits_how_many_run(self):
        alice, bob, carol = self.user("alice"), self.user("bob"), self.user("carol")
        first = self.match(alice, queued_at=iso(0))
        second = self.match(bob, queued_at=iso(10))
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(first), "running")
        self.assertEqual(self.status_of(second), "queued")

    def test_fifo_order(self):
        alice, bob, carol = self.user("alice"), self.user("bob"), self.user("carol")
        late = self.match(bob, queued_at=iso(10))
        early = self.match(alice, queued_at=iso(0))
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(early), "running")
        self.assertEqual(self.status_of(late), "queued")

    def test_a_frozen_player_is_not_in_the_pool(self):
        alice, bob = self.user("alice"), self.user("bob")
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND problem_id='gomoku'",
            (NOW, bob),
        )
        m = self.match(alice)
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(m), "queued")


class TestStartingGames(VersusCase):
    def test_a_new_game_is_created_after_promotion(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice)
        advance.run(self.cur, now=NOW, gate=1)
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(len(self.records_of(m)), 1)

    def _fail_games(self, match_id, count):
        """Finish `count` games with no verdict, as a failed evaluation does."""
        for _ in range(count):
            advance.run(self.cur, now=NOW, gate=1)
            record_id = self.records_of(match_id)[-1][0]
            self.cur.execute(
                "UPDATE records SET state='finished' WHERE id=?", (record_id,))
            # No outcome written: that is what `_failed` leaves behind.

    def test_a_match_stops_after_repeated_failures(self):
        """A game with no verdict does not count toward the target.

        Without a ceiling, a submission that cannot run makes the scheduler
        create a replacement once a second, forever: the match never reaches
        ten effective games because none of them produced a result. Observed
        in practice at 244 records in one match.
        """
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running")
        self._fail_games(m, 3)
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(m), "aborted")
        cur = self.cur.execute(
            "SELECT end_reason FROM matches WHERE id=?", (m,))
        self.assertEqual(cur.fetchone()[0], "repeated_failure")

    def test_it_stops_creating_records_too(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running")
        self._fail_games(m, 3)
        for _ in range(5):
            advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(len(self.records_of(m)), 3,
                         "no replacement after the ceiling")

    def test_a_win_resets_the_streak(self):
        """Consecutive, not total. One success means the code can run."""
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running")
        self._fail_games(m, 2)
        advance.run(self.cur, now=NOW, gate=1)
        record_id = self.records_of(m)[-1][0]
        self.cur.execute("UPDATE records SET state='finished' WHERE id=?",
                         (record_id,))
        self.cur.execute(
            "UPDATE versus_records SET outcome=? WHERE record_id=?",
            ('{"result": "a_win", "reason": "test", "aTags": [], "bTags": []}', record_id))
        self._fail_games(m, 2)
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(m), "running",
                         "two failures after a win is not a streak of four")

    def test_a_fresh_match_is_not_affected(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running")
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(m), "running")
        self.assertEqual(len(self.records_of(m)), 1)

    def test_only_one_game_in_flight(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running")
        for _ in range(3):
            advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(len(self.records_of(m)), 1)

    def test_the_next_game_starts_after_the_previous_one_finishes(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running")
        advance.run(self.cur, now=NOW, gate=1)
        (record_id,) = self.records_of(m)[0]
        self.cur.execute("UPDATE records SET state='finished' WHERE id=?", (record_id,))
        self.cur.execute(
            "UPDATE versus_records SET outcome=?, rating_a_before=1500,"
            " rating_a_after=1516, rating_b_before=1500, rating_b_after=1484"
            " WHERE record_id=?",
            ('{"result": "a_win", "reason": "test", "aTags": [], "bTags": []}', record_id),
        )
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(len(self.records_of(m)), 2)

    def test_game_index_counts_games_created(self):
        # Two games, the first voided: the second must be index 2, not 1.
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running")
        advance.run(self.cur, now=NOW, gate=1)
        (first,) = self.records_of(m)[0]
        self.cur.execute("UPDATE records SET state='finished' WHERE id=?", (first,))
        self.cur.execute(
            "UPDATE versus_records SET outcome=? WHERE record_id=?",
            ('{"result": "b_violation", "reason": "test", "aTags": [], "bTags": []}', first),
        )
        advance.run(self.cur, now=NOW, gate=1)
        indexes = [
            r[0]
            for r in self.cur.execute(
                "SELECT game_index FROM versus_records WHERE match_id=? ORDER BY record_id",
                (m,),
            )
        ]
        self.assertEqual(indexes, [1, 2])

    def test_the_game_records_which_submission_each_side_plays(self):
        """The record stores a reference; the code is read at dispatch (L63).

        The old shape copied both programs into every game -- 121 MB of
        duplicated text across 2190 games. What a game needs to remember is
        *which* submission it started from, not a second copy of it.
        """
        from heurena_server.versus import api as versus_api

        alice, bob = self.user("alice"), self.user("bob")
        self.cur.execute("UPDATE submissions SET code='# alice' WHERE user_id=?", (alice,))
        self.cur.execute("UPDATE submissions SET code='# bob' WHERE user_id=?", (bob,))
        m = self.match(alice, status="running")
        advance.run(self.cur, now=NOW, gate=1)
        (record_id,) = self.records_of(m)[0]
        files = rec.get(self.cur, record_id).files

        # Stored: references, not code.
        self.assertEqual(set(files), {"player_a.py", "player_b.py"})
        for value in files.values():
            self.assertEqual(set(value), {"submissionId"})

        # Resolved: the code the players had when the game was created, in the
        # contract's per-side shape (§1.1). The filename is what decides the
        # side and the language.
        resolved = versus_api.resolve_files(self.cur, files)
        self.assertEqual(resolved["a"]["source"], "# alice")
        self.assertEqual(resolved["a"]["language"], "python")
        self.assertEqual(resolved["b"]["source"], "# bob")
        self.assertEqual(resolved["b"]["language"], "python")

    def test_a_resubmission_does_not_change_a_game_already_created(self):
        """The reference is a snapshot, and it holds because rows are never deleted."""
        from heurena_server.versus import api as versus_api

        alice, bob = self.user("alice"), self.user("bob")
        self.cur.execute("UPDATE submissions SET code='# old' WHERE user_id=?", (alice,))
        m = self.match(alice, status="running")
        advance.run(self.cur, now=NOW, gate=1)
        (record_id,) = self.records_of(m)[0]

        # Alice resubmits while the game is queued.
        self.cur.execute("UPDATE submissions SET is_active=0 WHERE user_id=?", (alice,))
        self.cur.execute(
            "INSERT INTO submissions (user_id, problem_id, track, code,"
            " submitted_at, is_active) VALUES (?, 'gomoku', 'main', '# new', ?, 1)",
            (alice, NOW))

        resolved = versus_api.resolve_files(
            self.cur, rec.get(self.cur, record_id).files)
        self.assertEqual(resolved["a"]["source"], "# old",
                         "the game plays the code it was created with")

    def test_the_match_owner_is_player_a(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running")
        advance.run(self.cur, now=NOW, gate=1)
        (record_id,) = self.records_of(m)[0]
        a, b = self.cur.execute(
            "SELECT player_a, player_b FROM versus_records WHERE record_id=?",
            (record_id,),
        ).fetchone()
        self.assertEqual(a, alice)
        self.assertEqual(b, bob)

    def test_each_game_gets_a_fresh_seed(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running")
        advance.run(self.cur, now=NOW, gate=1)
        (first,) = self.records_of(m)[0]
        self.cur.execute("UPDATE records SET state='finished' WHERE id=?", (first,))
        self.cur.execute(
            "UPDATE versus_records SET outcome=? WHERE record_id=?",
            ('{"result": "a_win", "reason": "test", "aTags": [], "bTags": []}', first),
        )
        advance.run(self.cur, now=NOW, gate=1)
        seeds = [
            r[0]
            for r in self.cur.execute(
                "SELECT seed FROM records WHERE id IN"
                " (SELECT record_id FROM versus_records WHERE match_id=?)",
                (m,),
            )
        ]
        self.assertEqual(len(seeds), 2)
        self.assertNotEqual(seeds[0], seeds[1])


class TestMatchEnd(VersusCase):
    def test_a_match_at_target_finishes(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running", target=1)
        self.cur.execute("UPDATE matches SET status='finished' WHERE id=?", (m,))
        # Nothing to do: the match is already over.
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(m), "finished")

    def test_a_running_match_with_no_live_games_and_a_full_count_finishes(self):
        alice, bob = self.user("alice"), self.user("bob")
        m = self.match(alice, status="running", target=1)
        advance.run(self.cur, now=NOW, gate=1)
        (record_id,) = self.records_of(m)[0]
        self.cur.execute("UPDATE records SET state='finished' WHERE id=?", (record_id,))
        self.cur.execute(
            "UPDATE versus_records SET outcome=?, rating_a_before=1500,"
            " rating_a_after=1516, rating_b_before=1500, rating_b_after=1484"
            " WHERE record_id=?",
            ('{"result": "a_win", "reason": "test", "aTags": [], "bTags": []}', record_id),
        )
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(m), "finished")


class TestSnapshots(VersusCase):
    def test_nothing_is_frozen_before_the_end_time(self):
        self.user("alice")
        advance.run(self.cur, now=NOW, gate=1)
        self.assertEqual(
            self.cur.execute("SELECT COUNT(*) FROM rating_snapshots").fetchone()[0], 0
        )

    def test_the_ladder_is_frozen_once_the_problem_ends(self):
        alice = self.user("alice")
        self._finish_a_game(alice)
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        rows = self.cur.execute(
            "SELECT user_id, rating, rank FROM rating_snapshots ORDER BY rank"
        ).fetchall()
        # Both players, because both played: alice owns the match and the
        # helper's opponent was drawn into it. The freeze counts games played,
        # not matches owned (see test_an_opponent_only_player_is_frozen).
        self.assertEqual([row[0] for row in rows], [alice, alice + 1])
        self.assertEqual(rows[0][1], 1516)

    def test_anyone_in_the_pool_is_frozen(self):
        """L64: the snapshot's membership follows the ladder's.

        Carol submitted and never played. She is on the live ladder at 1500,
        so the final standings must carry her too -- otherwise the freeze
        would disagree with the last live table anyone saw.
        """
        alice = self.user("alice")
        self._finish_a_game(alice)
        carol = self.user("carol")
        self.cur.execute(
            "INSERT OR IGNORE INTO submissions (user_id, problem_id, track,"
            " code, submitted_at, is_active)"
            " VALUES (?, 'gomoku', 'main', 'x', ?, 1)", (carol, NOW))
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        ids = [r[0] for r in self.cur.execute("SELECT user_id FROM rating_snapshots")]
        self.assertIn(alice, ids)
        self.assertIn(carol, ids)

    def test_an_opponent_only_player_is_frozen(self):
        """Someone who never queued, but was drawn into someone else's match.

        The snapshot must include them: L14 makes it the final standings, and
        they played every game of it. The live ladder already counts them (its
        filter is `versus_records.player_a/player_b`); the freeze used
        `matches.user_id`, which is the *match owner*, so an opponent-only
        player was silently dropped from the standings at the moment the
        problem ended. Found by probe E against a live server.
        """
        alice = self.user("alice")
        bob = self.user("bob")           # in the pool, never queues
        self._finish_a_game(alice)       # bob is player_b in it
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        ids = [r[0] for r in self.cur.execute(
            "SELECT user_id FROM rating_snapshots ORDER BY rank")]
        self.assertIn(bob, ids,
                      "an opponent-only player must not vanish from the freeze")

    def test_the_frozen_ladder_matches_the_live_ladder(self):
        """The two ladders must be computed from the same membership rule.

        If the freeze and the live query disagree, the standings change at the
        moment the problem ends -- which is the one moment nobody can check
        them against the previous minute's.
        """
        from heurena_server.versus import store

        alice = self.user("alice")
        bob = self.user("bob")
        self._finish_a_game(alice)
        live = {row["username"] for row in store.ladder(self.cur, problem_id="gomoku", track="main",
                                                       frozen=False)}
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        frozen = {name for name, in self.cur.execute(
            "SELECT u.username FROM rating_snapshots s"
            " JOIN users u ON u.id = s.user_id WHERE s.problem_id='gomoku'")}
        self.assertEqual(frozen, live)

    def test_the_frozen_ladder_matches_the_live_one_row_for_row(self):
        """Not just the members: the same `gamesPlayed` and `rating` too.

        The final table is read after the freeze, and it is the one nobody can
        check against the previous minute's. A missing column there means the
        end of the contest says less than the middle of it did.
        """
        from heurena_server.versus import store

        alice = self.user("alice")
        self._finish_a_game(alice)
        live = store.ladder(self.cur, problem_id="gomoku", track="main",
                           frozen=False)
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        frozen = store.ladder(self.cur, problem_id="gomoku", track="main",
                             frozen=True)
        self.assertEqual(frozen, live)

    def test_the_snapshot_copies_last_submit_at(self):
        """The freeze records when the player had last submitted.

        Regression: `lastSubmitAt` is on every ladder row, so the frozen row
        has to carry it too. The row-for-row parity test above would pass with
        both sides NULL -- the helper that finishes a game never submits code
        -- so this one creates a submission and checks the timestamp itself.
        """
        from heurena_server.versus import store

        alice = self.user("alice")
        self._finish_a_game(alice)
        # The helper submits code as part of starting the match; pin the
        # timestamp so the assertion below names a known value.
        self.cur.execute(
            "UPDATE submissions SET submitted_at=? WHERE user_id=?"
            " AND problem_id='gomoku' AND track='main'",
            ("2026-11-19T00:00:00Z", alice),
        )

        live = {r["username"]: r for r in
                store.ladder(self.cur, problem_id="gomoku", track="main",
                            frozen=False)}["alice"]
        self.assertEqual(live["lastSubmitAt"], "2026-11-19T00:00:00Z")

        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        frozen = {r["username"]: r for r in
                  store.ladder(self.cur, problem_id="gomoku", track="main",
                              frozen=True)}["alice"]
        self.assertEqual(frozen["lastSubmitAt"], "2026-11-19T00:00:00Z")

    def test_last_submit_is_the_active_row_not_the_newest(self):
        """A player who went back to older code has an older active row.

        The two SQL formulations -- `is_active = 1` and `MAX(submitted_at)` --
        agree on every row in the production database today, because
        submitting always writes a newer timestamp. They disagree exactly when
        someone reverts, which is the case this test builds: the inactive row
        is newer than the active one.
        """
        from heurena_server.versus import store

        alice = self.user("alice")
        self._finish_a_game(alice)
        # `_finish_a_game` leaves one active row. Pin it, then add a newer
        # inactive one -- the code they moved away from.
        self.cur.execute(
            "UPDATE submissions SET submitted_at=? WHERE user_id=?"
            " AND problem_id='gomoku' AND track='main'",
            ("2026-01-01T00:00:00Z", alice),
        )
        self.cur.execute(
            "INSERT INTO submissions (user_id, problem_id, track, code,"
            " submitted_at, is_active) VALUES (?, 'gomoku', 'main', 'old', ?, 0)",
            (alice, "2026-06-01T00:00:00Z"),
        )

        row = {r["username"]: r for r in
               store.ladder(self.cur, problem_id="gomoku", track="main",
                           frozen=False)}["alice"]
        self.assertEqual(row["lastSubmitAt"], "2026-01-01T00:00:00Z",
                         "must be the active row, not the newest row")

    def test_a_later_submission_does_not_change_the_frozen_value(self):
        """The snapshot is a photograph, not a live join (L51).

        Play and submission continue after a track ends (L14). If the frozen
        row read `submissions` at request time, the final standings would
        change after the contest closed -- which is what the snapshot exists to
        prevent.
        """
        from heurena_server.versus import store

        alice = self.user("alice")
        self._finish_a_game(alice)
        self.cur.execute(
            "UPDATE submissions SET submitted_at=? WHERE user_id=?"
            " AND problem_id='gomoku' AND track='main'",
            ("2026-11-19T00:00:00Z", alice),
        )
        advance.run(self.cur, now=iso(86400 + 1), gate=1)

        # Newer code, submitted after the freeze.
        self.cur.execute(
            "UPDATE submissions SET is_active=0 WHERE user_id=?", (alice,))
        self.cur.execute(
            "INSERT INTO submissions (user_id, problem_id, track, code,"
            " submitted_at, is_active) VALUES (?, 'gomoku', 'main', 'y', ?, 1)",
            (alice, "2027-06-01T00:00:00Z"),
        )

        frozen = {r["username"]: r for r in
                  store.ladder(self.cur, problem_id="gomoku", track="main",
                              frozen=True)}["alice"]
        self.assertEqual(frozen["lastSubmitAt"], "2026-11-19T00:00:00Z",
                         "the snapshot must not follow later submissions")

    def test_the_snapshot_copies_the_record_column_by_column(self):
        """Not "the two agree" -- the actual values survived the copy.

        Comparing live to frozen would also pass if every column were zero, so
        this asserts the numbers themselves.
        """
        from heurena_server.versus import store

        alice = self.user("alice")
        self._finish_a_game(alice)
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        row = {r["username"]: r for r in
               store.ladder(self.cur, problem_id="gomoku", track="main",
                           frozen=True)}["alice"]
        self.assertEqual(row["wins"], 1)
        self.assertEqual(row["losses"], 0)
        self.assertEqual(row["draws"], 0)
        self.assertEqual(row["gamesPlayed"], 1)
        self.assertEqual(row["forfeits"], 0)
        self.assertIsNotNone(row["lastGameAt"],
                             "the freeze must record when the last game was")
        stored = self.cur.execute(
            "SELECT wins, losses, draws, forfeits, matches_played, last_game_at"
            " FROM rating_snapshots WHERE user_id=?", (alice,)).fetchone()
        self.assertEqual(stored[:5], (1, 0, 0, 0, 1))
        self.assertEqual(stored[5], row["lastGameAt"])

    def test_a_violation_is_frozen_as_a_forfeit_not_a_loss(self):
        """A voided game moves no rating and is not counted as a loss.

        Settled through `settle.apply`, not by editing the row: the point of
        this test is the settlement path (L24), and a helper that writes the
        outcome directly never exercises it.
        """
        from heurena_server.versus import settle, store

        alice = self.user("alice")
        # `advance` draws the opponent from the pool; it needs someone there.
        self.user("opp-alice")
        for name in ("alice", "opp-alice"):
            uid = self.cur.execute(
                "SELECT id FROM users WHERE username=?", (name,)).fetchone()[0]
            self.cur.execute(
                "INSERT OR IGNORE INTO submissions (user_id, problem_id, track,"
                " code, submitted_at, is_active)"
                " VALUES (?, 'gomoku', 'main', 'x', ?, 1)", (uid, NOW))
            self.cur.execute(
                "INSERT OR IGNORE INTO ratings (user_id, problem_id, track,"
                " value, updated_at) VALUES (?, 'gomoku', 'main', 1500, ?)",
                (uid, NOW))
        m = self.match(alice, status="running")
        advance.run(self.cur, now=NOW, gate=1)
        (record_id,) = self.records_of(m)[0]

        self.cur.execute(
            "UPDATE records SET state='finished', finished_at=? WHERE id=?",
            (NOW, record_id))
        settle.apply(
            self.cur, record_id=record_id, now=NOW,
            outcome={"result": "a_violation", "reason": "crashed",
                     "aTags": ["black_violation"],
                     "bTags": ["white_no_contest"]})

        # The violator is frozen (L22) and so off the ladder (L46).
        rows = {r["username"]: r for r in
                store.ladder(self.cur, problem_id="gomoku", track="main",
                            frozen=False)}
        self.assertNotIn("alice", rows)
        # The opponent stays, unbeaten and un-won: the game counted for
        # nothing (L24), so it is neither a win nor a loss.
        opponent = [n for n in rows if n != "alice"][0]
        self.assertEqual((rows[opponent]["wins"], rows[opponent]["losses"]),
                         (0, 0))
        # And the program's own counts say the same: `no_contest` only.
        stats = dict(self.cur.execute(
            "SELECT st.tag, st.count FROM submission_stats st"
            "  JOIN submissions s ON s.id = st.submission_id"
            "  JOIN users u ON u.id = s.user_id"
            " WHERE u.username=? AND st.tag IN ('win','loss','no_contest')",
            (opponent,)).fetchall())
        self.assertEqual(stats, {"no_contest": 1})

    def test_games_played_is_frozen_not_recounted(self):
        """Playing after the freeze must not change the frozen count.

        L14 lets people keep playing a track after it ends; the snapshot has to
        keep the number as it stood, which is why it is copied rather than
        counted at read time.
        """
        from heurena_server.versus import store

        alice = self.user("alice")
        self._finish_a_game(alice)
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        before = store.ladder(self.cur, problem_id="gomoku", track="main",
                             frozen=True)
        self.assertTrue(before, "the freeze wrote no rows")

        # A game after the freeze, on the same track: the live ladder would
        # count it, the snapshot must not. Written directly rather than
        # through `_finish_a_game`, which creates a fresh opponent each call
        # and would collide on the second one for the same user.
        opponent = self.user("late-opp")
        match_id = self.match(alice, status="finished")
        record_id = rec.create(
            self.cur, problem_id="gomoku", seed="s2",
            files={"player_a.py": "a", "player_b.py": "b"}, players=2, now=NOW)
        self.cur.execute(
            "INSERT INTO versus_records (record_id,match_id,game_index,"
            " player_a,player_b,outcome)"
            " VALUES (?,?,2,?,?,'{\"result\": \"a_win\", \"reason\": \"test\", \"aTags\": [], \"bTags\": []}')",
            (record_id, match_id, alice, opponent))
        self.cur.execute(
            "UPDATE records SET state='finished' WHERE id=?", (record_id,))
        live = store.live_ladder(self.cur, problem_id="gomoku", track="main")
        frozen = store.ladder(self.cur, problem_id="gomoku", track="main",
                             frozen=True)
        self.assertEqual(frozen, before)
        self.assertGreater(
            sum(r["gamesPlayed"] for r in live),
            sum(r["gamesPlayed"] for r in frozen),
            "the post-freeze game should show on the live ladder only")

    def test_a_frozen_player_is_not_in_the_snapshot(self):
        """L46: the snapshot photographs the ladder as it stood at the end.

        A frozen player was not on the ladder then, so they are not in the
        photograph. Resubmitting afterwards does not put them in it.
        """
        alice = self.user("alice")
        self._finish_a_game(alice)
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND is_active=1",
            (NOW, alice),
        )
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        ids = [r[0] for r in self.cur.execute(
            "SELECT user_id FROM rating_snapshots")]
        self.assertNotIn(alice, ids, "a frozen player must not be in the freeze")
        self.assertIn(alice + 1, ids, "the other player still is")

    def test_a_resubmission_after_the_freeze_does_not_change_it(self):
        """The snapshot is a photograph, not a view (L14 / L46)."""
        alice = self.user("alice")
        self._finish_a_game(alice)
        self.cur.execute(
            "UPDATE submissions SET frozen_at=? WHERE user_id=? AND is_active=1",
            (NOW, alice),
        )
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        before = self.cur.execute(
            "SELECT user_id, rating, rank FROM rating_snapshots ORDER BY rank"
        ).fetchall()
        self.cur.execute("UPDATE submissions SET is_active=0 WHERE user_id=?", (alice,))
        self.cur.execute(
            "INSERT INTO submissions (user_id,problem_id,code,submitted_at,is_active)"
            " VALUES (?, 'gomoku', 'new', ?, 1)",
            (alice, NOW),
        )
        advance.run(self.cur, now=iso(86400 + 2), gate=1)
        after = self.cur.execute(
            "SELECT user_id, rating, rank FROM rating_snapshots ORDER BY rank"
        ).fetchall()
        self.assertEqual(before, after, "the snapshot must not follow a resubmission")

    def test_everyone_frozen_writes_no_snapshot_and_keeps_retrying(self):
        """Accepted limitation (L46).

        With nobody eligible there are no rows to write, and existence of rows
        is what marks the problem ended. So it stays `ongoing` and the tick
        retries. The visible ladder is empty either way; the only difference
        is the `status` string.
        """
        alice = self.user("alice")
        self._finish_a_game(alice)
        self.cur.execute("UPDATE submissions SET frozen_at=?", (NOW,))
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        self.assertEqual(
            self.cur.execute("SELECT COUNT(*) FROM rating_snapshots").fetchone()[0], 0
        )

    def test_equal_ratings_are_ranked_deterministically(self):
        a, b = self.user("alice"), self.user("bob")
        self._finish_a_game(a)
        self._finish_a_game(b)
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        first = self.cur.execute(
            "SELECT user_id FROM rating_snapshots ORDER BY rank"
        ).fetchall()
        self.cur.execute("DELETE FROM rating_snapshots")
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        second = self.cur.execute(
            "SELECT user_id FROM rating_snapshots ORDER BY rank"
        ).fetchall()
        self.assertEqual(first, second, "same data must produce the same ranking")

    def test_a_second_tick_does_not_freeze_twice(self):
        alice = self.user("alice")
        self._finish_a_game(alice)
        advance.run(self.cur, now=iso(86400 + 1), gate=1)
        frozen_at_end = self.cur.execute(
            "SELECT COUNT(*) FROM rating_snapshots").fetchone()[0]
        advance.run(self.cur, now=iso(86400 + 2), gate=1)
        self.assertEqual(
            self.cur.execute("SELECT COUNT(*) FROM rating_snapshots").fetchone()[0],
            frozen_at_end,
        )

    def _finish_a_game(self, user_id, verdict="a_win"):
        """Give `user_id` one finished game so they qualify for the ladder.

        `verdict` is the platform's five-value field; a violation leaves the
        ratings alone (L24), which is why the rating update is skipped there.
        """
        opponent = self.user(f"opp-{user_id}")
        m = self.match(user_id, status="running")
        advance.run(self.cur, now=NOW, gate=1)
        (record_id,) = self.records_of(m)[0]
        # `finished_at` too: a real finish writes it (dispatch.record.finish),
        # and the ladder's "last game" column reads it. Setting the state only
        # would leave the column NULL and make that column untestable here.
        self.cur.execute(
            "UPDATE records SET state='finished', finished_at=? WHERE id=?",
            (NOW, record_id),
        )
        self.cur.execute(
            "UPDATE versus_records SET outcome=?, rating_a_before=1500,"
            " rating_a_after=1516, rating_b_before=1500, rating_b_after=1484"
            " WHERE record_id=?",
            (f'{{"result":"{verdict}"}}', record_id),
        )
        if verdict == "a_win":
            self.cur.execute(
                "UPDATE ratings SET value=1516"
                " WHERE user_id=? AND problem_id='gomoku'",
                (user_id,),
            )


if __name__ == "__main__":
    unittest.main()

class TestFileReferences(unittest.TestCase):
    """L63: `records.files` holds submission ids; dispatch expands them.

    Since the isolate migration the expansion is not a flat map any more: the
    contract (§1.1) shapes it as `players.<side>.{source, language}`. These
    tests pin the two halves -- the reference resolution and the reshape.
    """

    def test_a_literal_file_is_reshaped_by_its_name(self):
        """An older record (or another problem type) may still store code.

        The filename is the only thing left that can say which side it is and
        what language it is written in, so `player_a.cpp` -> side `a`,
        language `cpp`.
        """
        import sqlite3
        from heurena_server.versus import api as versus_api

        c = sqlite3.connect(":memory:", isolation_level=None)
        try:
            resolved = versus_api.resolve_files(
                c.cursor(), {"player_a.py": "code", "player_b.cpp": "cpp code"})
        finally:
            c.close()
        self.assertEqual(resolved["a"],
                         {"source": "code", "language": "python",
                          "modelId": None})
        self.assertEqual(resolved["b"],
                         {"source": "cpp code", "language": "cpp",
                          "modelId": None})

    def test_a_file_that_is_not_a_player_file_is_skipped(self):
        """Z1, on the resolver side: there is no general-purpose channel.

        A record that carries `judge.py` (or any name that is not
        `player_<side>.<supported-suffix>`) must not produce a player entry --
        the contract says a player's code has exactly one entry point.
        """
        import sqlite3
        from heurena_server.versus import api as versus_api

        c = sqlite3.connect(":memory:", isolation_level=None)
        try:
            resolved = versus_api.resolve_files(
                c.cursor(),
                {"judge.py": "evil", "renju.py": "also evil",
                 "player_a.py": "real"},)
        finally:
            c.close()
        self.assertEqual(set(resolved), {"a"})

    def test_an_unsupported_suffix_is_skipped(self):
        import sqlite3
        from heurena_server.versus import api as versus_api

        c = sqlite3.connect(":memory:", isolation_level=None)
        try:
            resolved = versus_api.resolve_files(
                c.cursor(), {"player_a.rs": "fn main(){}"})
        finally:
            c.close()
        self.assertEqual(resolved, {})

    def test_a_dangling_reference_raises(self):
        """A record pointing at a submission that is gone must fail loudly.

        Handing the sandbox an empty player would produce a game that looks
        like a crash rather than the bookkeeping error it is.
        """
        import sqlite3
        from heurena_server.versus import api as versus_api

        c = sqlite3.connect(":memory:", isolation_level=None)
        c.execute("CREATE TABLE submissions"
                  " (id INTEGER PRIMARY KEY, code TEXT, model_id INTEGER)")
        try:
            with self.assertRaises(KeyError):
                versus_api.resolve_files(
                    c.cursor(), {"player_a.py": {"submissionId": 999}})
        finally:
            c.close()
