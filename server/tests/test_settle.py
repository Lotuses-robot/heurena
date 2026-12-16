"""Settling one game: what it does to ratings, matches, and submissions.

These tests exist because the failure modes here are silent. A wrongly-aborted
match keeps running and nobody notices until the ladder looks odd; a rating
updated twice shows up as a slightly wrong number weeks later. None of it
crashes.

The setup helper is deliberately small: make a game, dispatch it, hand back an
outcome, assert on tables.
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
from heurena_server.versus import advance, settle
from heurena_server.versus.rules import elo

NOW = "2026-11-19T10:00:00Z"


def iso(seconds: int) -> str:
    base = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class VersusCase(unittest.TestCase):
    """A database with one versus problem and two players, ready to settle."""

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
        self.alice = self._user("alice")
        self.bob = self._user("bob")
        for uid in (self.alice, self.bob):
            self.cur.execute(
                "INSERT INTO submissions (user_id,problem_id,code,submitted_at)"
                " VALUES (?,?,?,?)",
                (uid, "gomoku", "code", NOW),
            )
            self.cur.execute(
                "INSERT INTO ratings (user_id,problem_id,value,updated_at)"
                " VALUES (?,?,1500,?)",
                (uid, "gomoku", NOW),
            )
        self.match = self._match(self.alice)

    def _user(self, name):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW),
        )
        return self.cur.lastrowid

    def _match(self, user_id, status="running"):
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,?,?,?,10)",
            (user_id, "gomoku", status, NOW),
        )
        return self.cur.lastrowid

    def start_game(self, a=None, b=None, match_id=None):
        """Create and dispatch one game. Returns the record id."""
        a = a if a is not None else self.alice
        b = b if b is not None else self.bob
        record_id = rec.create(
            self.cur,
            problem_id="gomoku",
            seed="seed",
            files={"player_a.py": "A", "player_b.py": "B"},
            players=2,
            now=NOW,
        )
        # The submission ids too: `advance` writes them when it creates the
        # game, and settlement credits counts against them (L64).
        sub_a = self.cur.execute(
            "SELECT id FROM submissions WHERE user_id=?", (a,)).fetchone()[0]
        sub_b = self.cur.execute(
            "SELECT id FROM submissions WHERE user_id=?", (b,)).fetchone()[0]
        self.cur.execute(
            "INSERT INTO versus_records"
            " (record_id,match_id,game_index,player_a,player_b,"
            "  submission_a,submission_b)"
            " VALUES (?,?,1,?,?,?,?)",
            (record_id, match_id or self.match, a, b, sub_a, sub_b),
        )
        claimed = rec.claim(self.cur, token="A", now=NOW, deadline=iso(90))
        return record_id, claimed.key

    def play(self, verdict, a=None, b=None, match_id=None):
        record_id, key = self.start_game(a, b, match_id)
        self.finish(key)
        settle.apply(
            self.cur, record_id=record_id,
            outcome={"result": verdict, "reason": "test",
                     "aTags": [], "bTags": []}, now=NOW
        )
        return record_id

    def finish(self, key):
        """The route's half: mark the record finished, then settle it.

        Kept separate so a test can exercise the ordering the route guarantees.
        """
        result = rec.finish(self.cur, key=key, now=NOW)
        assert result.status == "ok", result.status

    def rating(self, user):
        return self.cur.execute(
            "SELECT value FROM ratings WHERE user_id=? AND problem_id='gomoku'",
            (user,),
        ).fetchone()[0]

    def row(self, record_id):
        return self.cur.execute(
            "SELECT outcome, verdict, rating_a_before, rating_a_after,"
            " rating_b_before, rating_b_after"
            " FROM versus_records WHERE record_id=?",
            (record_id,),
        ).fetchone()

    def match_status(self, match_id=None):
        return self.cur.execute(
            "SELECT status FROM matches WHERE id=?", (match_id or self.match,)
        ).fetchone()[0]


class TestNormalResult(VersusCase):
    def test_ratings_move_by_the_elo_amount(self):
        self.play("a_win")
        a_new, b_new = elo.new_ratings(1500, 1500, "a_win")
        self.assertEqual(self.rating(self.alice), a_new)
        self.assertEqual(self.rating(self.bob), b_new)

    def test_the_snapshot_is_written(self):
        record_id = self.play("b_win")
        outcome, verdict, a_before, a_after, b_before, b_after = self.row(record_id)
        self.assertEqual(verdict, "b_win")
        self.assertEqual((a_before, b_before), (1500, 1500))
        a_new, b_new = elo.new_ratings(1500, 1500, "b_win")
        self.assertEqual((a_after, b_after), (a_new, b_new))

    def test_the_judges_answer_is_stored_verbatim(self):
        record_id, key = self.start_game()
        self.finish(key)
        settle.apply(
            self.cur,
            record_id=record_id,
            outcome={"result": "a_win", "reason": "five_in_a_row",
                     "aTags": [], "bTags": [], "moves": 23},
            now=NOW,
        )
        outcome = self.row(record_id)[0]
        self.assertIn("five_in_a_row", outcome)
        self.assertIn("23", outcome)

    def test_a_draw_leaves_both_where_they_were(self):
        self.play("draw")
        self.assertEqual(self.rating(self.alice), 1500)
        self.assertEqual(self.rating(self.bob), 1500)


class TestMatchCompletion(VersusCase):
    """Settling does not end a match; `advance.run` does.

    These tests settle a game and then run a tick, because that is the pair of
    operations the server performs. Whether the count is effective-games or
    created-games is a property of the tick, not of settle.
    """

    def tick(self):
        """One scheduler round: settles nothing, starts the next game."""
        advance.run(self.cur, now=NOW, gate=1)

    def finish_current(self, verdict):
        """Dispatch and settle whatever game the tick most recently created.

        `advance` leaves a game in 'created'; a sandbox has to claim it before
        a result can arrive, which is what this stands in for.
        """
        row = self.cur.execute(
            "SELECT v.record_id, r.state FROM versus_records v"
            " JOIN records r ON r.id=v.record_id"
            " WHERE v.match_id=? AND r.state IN ('created','dispatched')"
            " ORDER BY v.record_id DESC LIMIT 1",
            (self.match,),
        ).fetchone()
        self.assertIsNotNone(row, "there should be a game in flight")
        record_id, state = row
        if state == "created":
            claimed = rec.claim(self.cur, token="A", now=NOW, deadline=iso(90))
            self.assertEqual(claimed.id, record_id)
        else:
            claimed = rec.get(self.cur, record_id)
        rec.finish(self.cur, key=claimed.key, now=NOW)
        settle.apply(self.cur, record_id=record_id,
                     outcome={"result": verdict, "reason": "test",
                     "aTags": [], "bTags": []}, now=NOW)

    def setUp(self):
        super().setUp()
        self.cur.execute(
            "UPDATE matches SET status='running' WHERE id=?", (self.match,)
        )

    def test_a_short_match_stays_running(self):
        self.tick()                     # start game 1
        self.finish_current("a_win")
        self.tick()                     # match still running, game 2 starts
        self.assertEqual(self.match_status(), "running")

    def test_the_tenth_effective_game_finishes_the_match(self):
        self.cur.execute("UPDATE matches SET games_target=2 WHERE id=?", (self.match,))
        self.tick()
        self.finish_current("a_win")
        self.tick()
        self.assertEqual(self.match_status(), "running")
        self.finish_current("b_win")
        self.tick()
        self.assertEqual(self.match_status(), "finished")

    def test_a_voided_game_does_not_count(self):
        """L26: play until ten *effective* games.

        The violation here is the opponent's, so the match (Alice's) keeps
        running and draws a replacement. A voided game counts toward neither
        the target nor anything else, so after one win and one void there is
        still only one effective game.

        Carol is needed because Bob is frozen by his own violation, and without
        a third player the pool would be empty -- the L20 case, tested
        separately.
        """
        carol = self._extra_player("carol")
        self.cur.execute("UPDATE matches SET games_target=2 WHERE id=?", (self.match,))
        self.tick()
        self.finish_current("a_win")
        self.tick()
        self.finish_current("b_violation")
        self.tick()
        self.assertEqual(
            self.match_status(), "running", "only one effective game so far")
        self.finish_current("a_win")
        self.tick()
        self.assertEqual(self.match_status(), "finished")

    def test_an_emptied_pool_leaves_the_match_running(self):
        """After the opponent is frozen there may be nobody left to draw.

        The match keeps running and holds the gate. L20: that is a management
        problem, not something to resolve by ending the match early -- the
        owner has done nothing wrong.
        """
        self.tick()
        self.finish_current("a_win")
        self.tick()
        self.finish_current("b_violation")
        self.tick()
        self.assertEqual(self.match_status(), "running")
        self.assertIsNone(
            self.cur.execute(
                "SELECT 1 FROM versus_records v JOIN records r ON r.id=v.record_id"
                " WHERE v.match_id=? AND r.state IN ('created','dispatched')",
                (self.match,),
            ).fetchone(),
            "no new game could be started",
        )

    def _extra_player(self, name):
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            (name, "x", NOW),
        )
        uid = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO submissions (user_id,problem_id,code,submitted_at)"
            " VALUES (?,?,?,?)",
            (uid, "gomoku", "code", NOW),
        )
        self.cur.execute(
            "INSERT INTO ratings (user_id,problem_id,value,updated_at)"
            " VALUES (?,?,1500,?)",
            (uid, "gomoku", NOW),
        )
        return uid


class TestViolation(VersusCase):
    def test_the_game_is_voided_and_no_rating_moves(self):
        record_id = self.play("a_violation")
        self.assertEqual(self.rating(self.alice), 1500)
        self.assertEqual(self.rating(self.bob), 1500)
        row = self.row(record_id)
        self.assertEqual(row[1], "a_violation")
        self.assertEqual(row[2:], (None, None, None, None))

    def test_the_violators_submission_is_frozen(self):
        self.play("a_violation")
        frozen = self.cur.execute(
            "SELECT frozen_at FROM submissions WHERE user_id=? AND problem_id='gomoku'"
            " AND is_active=1",
            (self.alice,),
        ).fetchone()[0]
        self.assertIsNotNone(frozen)

    def test_the_opponents_submission_is_not_frozen(self):
        self.play("a_violation")
        frozen = self.cur.execute(
            "SELECT frozen_at FROM submissions WHERE user_id=? AND problem_id='gomoku'"
            " AND is_active=1",
            (self.bob,),
        ).fetchone()[0]
        self.assertIsNone(frozen)

    def test_the_violators_own_match_is_aborted(self):
        self.play("a_violation")
        self.assertEqual(self.match_status(), "aborted")

    def test_the_opponents_match_keeps_running(self):
        """L26: the opponent draws a replacement and keeps going.

        The game belongs to Alice's match and Alice violated, so *her* match
        stops. Bob was only drawn in; his own match is none of this.
        """
        bobs_match = self._match(self.bob)
        self.play("a_violation")
        self.assertEqual(self.match_status(), "aborted")
        self.assertEqual(self.match_status(bobs_match), "running")

    def test_the_opponents_rating_is_untouched(self):
        """L24: a void settles nothing. Both sides keep their rating."""
        self.play("a_violation")
        self.assertEqual(self.rating(self.alice), 1500)
        self.assertEqual(self.rating(self.bob), 1500)

    def test_b_violating_stops_bobs_match_and_leaves_the_game_running(self):
        """The trap L26 exists for.

        The game belongs to Alice's match, but Bob is the one who broke the
        rules. Alice has done nothing wrong: her match keeps running (it will
        draw a replacement). Bob's own match stops, because he has just been
        removed from the pool.
        """
        bobs_match = self._match(self.bob)
        self.play("b_violation")
        self.assertEqual(self.match_status(), "running")
        self.assertEqual(self.match_status(bobs_match), "aborted")
        self.assertEqual(self.rating(self.alice), 1500)
        self.assertEqual(self.rating(self.bob), 1500)

    def test_a_queued_match_on_another_problem_is_not_touched(self):
        """Freezing is per problem (L22); aborting must be too."""
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,"
            " fingerprint,loaded_at)"
            " VALUES ('other','O','versus','s.md','j.py',?,?,512,'fp',?)",
            (iso(-86400), iso(86400), NOW))
        # Carol has no match on gomoku, so the unique index allows this one.
        self.cur.execute(
            "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
            ("carol", "x", NOW))
        carol = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO submissions (user_id,problem_id,code,submitted_at)"
            " VALUES (?,?,?,?)", (carol, "other", "code", NOW))
        self.cur.execute(
            "INSERT INTO ratings (user_id,problem_id,value,updated_at)"
            " VALUES (?,?,1500,?)", (carol, "other", NOW))
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,?,'queued',?,10)", (carol, "other", NOW))
        other = self.cur.lastrowid
        self.play("a_violation")
        self.assertEqual(self.match_status(other), "queued")

    def test_freezing_is_per_problem(self):
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,"
            " fingerprint,loaded_at)"
            " VALUES ('other','O','versus','s.md','judge.py',?,?,512,'fp',?)",
            (iso(-86400), iso(86400), NOW),
        )
        self.cur.execute(
            "INSERT INTO submissions (user_id,problem_id,code,submitted_at)"
            " VALUES (?,?,?,?)",
            (self.alice, "other", "code", NOW),
        )
        self.play("a_violation")
        other_frozen = self.cur.execute(
            "SELECT frozen_at FROM submissions WHERE user_id=? AND problem_id='other'",
            (self.alice,),
        ).fetchone()[0]
        self.assertIsNone(other_frozen, "other problems are unaffected")


class TestRefusals(VersusCase):
    def test_settling_an_unknown_record_raises(self):
        # The route only reaches settle after `finish` said ok, so this is a
        # caller bug rather than a user-visible path. Loud is right.
        with self.assertRaises(KeyError):
            settle.apply(self.cur, record_id=999999, outcome={"result": "a_win", "reason": "test", "aTags": [], "bTags": []}, now=NOW)

    def test_a_bad_outcome_changes_nothing(self):
        record_id, key = self.start_game()
        self.finish(key)
        with self.assertRaises(ValueError):
            settle.apply(
                self.cur, record_id=record_id, outcome={"result": "black_win", "reason": "test", "aTags": [], "bTags": []}, now=NOW
            )
        self.assertEqual(self.rating(self.alice), 1500)
        self.assertIsNone(self.row(record_id)[1], "no verdict was written")


if __name__ == "__main__":
    unittest.main()

class TestTagsAreCredited(VersusCase):
    """L61: `aTags` go to player a, `bTags` to player b, counted per phrase."""

    def _tags(self, user):
        """This player's counts, summed over every submission they made.

        The counts are per submission (L64); a player's total is the sum, the
        same way the ladder derives it.
        """
        return dict(self.cur.execute(
            "SELECT st.tag, SUM(st.count)"
            "  FROM submission_stats st"
            "  JOIN submissions s ON s.id = st.submission_id"
            " WHERE s.user_id=? GROUP BY st.tag",
            (user,)).fetchall())

    def test_each_side_gets_its_own_list(self):
        record_id, key = self.start_game()
        self.finish(key)
        settle.apply(
            self.cur, record_id=record_id, now=NOW,
            outcome={"result": "a_win", "reason": "five_in_a_row",
                     "aTags": ["black_win"], "bTags": ["white_lose"]})
        # Both vocabularies: the pack's phrase and the platform's outcome
        # word. They answer different questions (L64).
        self.assertEqual(self._tags(self.alice), {"black_win": 1, "win": 1})
        self.assertEqual(self._tags(self.bob), {"white_lose": 1, "loss": 1})

    def test_counts_accumulate_across_games(self):
        for _ in range(3):
            record_id, key = self.start_game()
            self.finish(key)
            settle.apply(
                self.cur, record_id=record_id, now=NOW,
                outcome={"result": "a_win", "reason": "five_in_a_row",
                         "aTags": ["black_win"],
                         "bTags": ["white_lose"]})
        self.assertEqual(self._tags(self.alice), {"black_win": 3, "win": 3})

    def test_a_voided_game_still_credits_tags(self):
        """The rating is untouched (L24); the fact is still a fact."""
        record_id, key = self.start_game()
        self.finish(key)
        settle.apply(
            self.cur, record_id=record_id, now=NOW,
            outcome={"result": "a_violation", "reason": "crashed",
                     "aTags": ["black_violation"],
                     "bTags": ["white_no_contest"]})
        # The violator is `violation`, the opponent `no_contest` -- in the
        # platform's vocabulary as well as the pack's.
        # `a_violation` means side a violated: alice gets `violation`, bob
        # gets `no_contest` -- in both vocabularies.
        self.assertEqual(self._tags(self.alice),
                         {"black_violation": 1, "violation": 1})
        self.assertEqual(self._tags(self.bob),
                         {"white_no_contest": 1, "no_contest": 1})


class TestEvaluationFailedIsNoVerdict(VersusCase):
    """D15/T15: a judge-marked evaluation failure is a no-verdict game."""

    def test_evaluation_failed_outcome_leaves_outcome_null_and_ratings_alone(self):
        record_id, key = self.start_game()
        self.finish(key)
        settle.apply(
            self.cur, record_id=record_id,
            outcome={"result": "a_win", "reason": "x", "aTags": [], "bTags": [],
                     "evaluationFailed": True}, now=NOW)
        row = self.cur.execute(
            "SELECT outcome, verdict FROM versus_records WHERE record_id=?",
            (record_id,)).fetchone()
        self.assertIsNone(row[0])
        self.assertIsNone(row[1])
        for uid in (self.alice, self.bob):
            value = self.cur.execute(
                "SELECT value FROM ratings WHERE user_id=? AND problem_id='gomoku'",
                (uid,)).fetchone()[0]
            self.assertEqual(value, 1500)

    def test_evaluation_failed_counts_toward_failure_streak(self):
        record_id, key = self.start_game()
        self.finish(key)
        settle.apply(
            self.cur, record_id=record_id,
            outcome={"evaluationFailed": True, "reason": "x"}, now=NOW)
        self.assertEqual(advance._failure_streak(self.cur, self.match), 1)
