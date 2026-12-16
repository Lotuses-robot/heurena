"""Advancing on the event, not on the clock.

`advance.run` was only ever called from the scheduler, once a second. So a
game that finished in the same wall-clock second it started waited up to a
full second before the next one was created -- ten times per match. These
tests pin the two new entry points that remove that wait:

    on_result(cur, record_id=...)   a result arrived; finish or continue
    push_queue(cur, ...)            the pool changed; try to promote

Both must be **identical in effect** to the tick, because the tick stays as
the backstop: anything the event path missed (an organiser editing the
database, a crash mid-transaction) is corrected within a second.

The third thing here is the transaction boundary. The scheduler used to run
dispatch, versus, and core work inside one transaction, so a `KeyError` in
versus rolled back the reclaim of expired evaluations -- and would do it again
on every tick. A versus failure must not stop dispatch from recovering.

The fourth is the failed-evaluation path. `dispatch.api._failed` settles a
crashed evaluation and used to stop there, leaving the replacement game and the
three-failure abort to the tick. `TestFailedEvaluationAdvances` drives that
same `ok:false` entry point the sandbox uses; with the tick gone, nothing else
would ever produce the next game.
"""

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from heurena_server.core import accounts, db
from heurena_server.core.db import create_schema
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import api as dispatch_api
from heurena_server.dispatch import record as records
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA
from heurena_server import scheduler

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)
from heurena_server.versus import advance

NOW = "2026-11-19T10:00:00Z"


def iso(seconds: int) -> str:
    base = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Base(unittest.TestCase):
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
            (name, "x", NOW))
        uid = self.cur.lastrowid
        self.cur.execute(
            "INSERT INTO submissions (user_id,problem_id,code,submitted_at)"
            " VALUES (?,?,?,?)", (uid, "gomoku", "code", submitted_at or NOW))
        self.cur.execute(
            "INSERT INTO ratings (user_id,problem_id,value,updated_at)"
            " VALUES (?,?,1500,?)", (uid, "gomoku", NOW))
        return uid

    def match(self, user_id, *, status="queued", queued_at=None, target=10,
              problem_id="gomoku"):
        self.cur.execute(
            "INSERT INTO matches (user_id,problem_id,status,queued_at,games_target)"
            " VALUES (?,?,?,?,?)",
            (user_id, problem_id, status, queued_at or NOW, target))
        return self.cur.lastrowid

    def records_of(self, match_id):
        return [r[0] for r in self.cur.execute(
            "SELECT record_id FROM versus_records WHERE match_id=? ORDER BY record_id",
            (match_id,))]

    def status_of(self, match_id):
        return self.cur.execute(
            "SELECT status FROM matches WHERE id=?", (match_id,)).fetchone()[0]

    def settle(self, record_id, result="a_win", *, now=NOW):
        """Finish one record the way /result would, minus the http layer."""
        self.cur.execute("UPDATE records SET state='finished' WHERE id=?", (record_id,))
        from heurena_server.versus import settle
        settle.apply(self.cur, record_id=record_id,
                     outcome={"result": result, "reason": "test",
                         "aTags": [], "bTags": []}, now=now)

    def running_match_with_one_game(self, target=10):
        alice, bob = self.user("alice"), self.user("bob")
        match_id = self.match(alice, status="running", target=target)
        advance.run(self.cur, now=NOW, gate=1)
        return alice, bob, match_id, self.records_of(match_id)[0]


class TestOnResult(Base):
    """A result arrives; the next game starts without waiting for a tick."""

    def test_the_next_game_is_created_immediately(self):
        alice, bob, match_id, record_id = self.running_match_with_one_game()
        self.assertEqual(len(self.records_of(match_id)), 1)

        self.settle(record_id)
        advance.on_result(self.cur, record_id=record_id, now=NOW, gate=1)

        self.assertEqual(len(self.records_of(match_id)), 2,
                         "the next game must exist before the tick runs")

    def test_the_tenth_game_finishes_the_match_immediately(self):
        # target=1: the first result is also the last.
        alice, bob, match_id, record_id = self.running_match_with_one_game(target=1)
        self.settle(record_id)
        advance.on_result(self.cur, record_id=record_id, now=NOW, gate=1)
        self.assertEqual(self.status_of(match_id), "finished")

    def test_a_voided_game_does_not_count_toward_the_target(self):
        """L26: ten *effective* games. A violation must not end the match."""
        alice, bob, match_id, record_id = self.running_match_with_one_game(target=1)
        self.settle(record_id, "a_violation", now=NOW)
        advance.on_result(self.cur, record_id=record_id, now=NOW, gate=1)
        # The violator owns this match, so it is aborted -- not finished, and
        # not advanced to a second game.
        self.assertEqual(self.status_of(match_id), "aborted")
        self.assertEqual(len(self.records_of(match_id)), 1)

    def test_on_result_twice_is_harmless(self):
        alice, bob, match_id, record_id = self.running_match_with_one_game()
        self.settle(record_id)
        advance.on_result(self.cur, record_id=record_id, now=NOW, gate=1)
        created = self.records_of(match_id)
        advance.on_result(self.cur, record_id=record_id, now=NOW, gate=1)
        self.assertEqual(self.records_of(match_id), created,
                         "a repeated event must not create a second game")

    def test_on_result_matches_what_the_tick_would_do(self):
        alice, bob, match_id, record_id = self.running_match_with_one_game()
        self.settle(record_id)
        advance.on_result(self.cur, record_id=record_id, now=NOW, gate=1)
        via_event = self.records_of(match_id)

        # Fresh database, same events, but let the tick do the advancing.
        self.setUp()
        alice, bob, match_id, record_id = self.running_match_with_one_game()
        self.settle(record_id)
        advance.run(self.cur, now=NOW, gate=1)
        via_tick = self.records_of(match_id)

        self.assertEqual(len(via_event), len(via_tick),
                         "the event path and the tick must agree on the count")

    def test_a_record_with_no_versus_half_is_ignored(self):
        """Not every record is a versus game -- a future kind shares this table.

        `on_result` is registered per kind, but a stale registration or a
        record created by another type must not raise out of /result and roll
        back the settlement that already happened.
        """
        alice, bob = self.user("alice"), self.user("bob")
        self.cur.execute(
            "INSERT INTO records (problem_id,seed,files,players,state,created_at)"
            " VALUES ('gomoku','s','{}',2,'finished',?)", (NOW,))
        orphan = self.cur.lastrowid
        advance.on_result(self.cur, record_id=orphan, now=NOW, gate=1)  # no raise


class TestPushQueue(Base):
    """The pool changed; promotions that are now possible happen now."""

    def test_a_queued_match_promotes_when_an_opponent_appears(self):
        alice = self.user("alice")
        match_id = self.match(alice)
        advance.push_queue(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(match_id), "queued", "no opponent yet")

        self.user("bob")
        advance.push_queue(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(match_id), "running")

    def test_the_gate_still_applies(self):
        alice, bob = self.user("alice"), self.user("bob")
        running = self.match(alice, status="running")
        queued = self.match(bob)
        advance.push_queue(self.cur, now=NOW, gate=1)
        self.assertEqual(self.status_of(queued), "queued",
                         "the gate is full; promotion must wait")

    def test_a_lonely_head_does_not_block_another_problem(self):
        """The head is alone on its problem; the match behind it still starts.

        Under the old global gate the head being unstartable stopped the scan
        entirely, so one lonely player froze every problem. The gate is now
        per problem, so the scan skips what cannot start and keeps going --
        see tests/test_gate.py for the full matrix.
        """
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,"
            " fingerprint,loaded_at)"
            " VALUES ('solo','S','versus','s.md','judge.py',?,?,512,'fp',?)",
            (iso(-86400), iso(86400), NOW))
        lonely = self.user("alice")
        # `user()` always submits to gomoku; move both rows so alice is on the
        # solo problem. Updating only `submissions` leaves a rating row behind
        # that the pool query still joins to, and she would not be alone.
        self.cur.execute("UPDATE submissions SET problem_id='solo' WHERE user_id=?",
                         (lonely,))
        self.cur.execute("UPDATE ratings SET problem_id='solo' WHERE user_id=?",
                         (lonely,))
        queued_lonely = self.match(lonely, queued_at=iso(0), problem_id='solo')

        bob, carol = self.user("bob"), self.user("carol")
        queued_bob = self.match(bob, queued_at=iso(10))
        self.match(carol, queued_at=iso(11))   # bob needs an opponent

        advance.push_queue(self.cur, now=NOW, gate=1)

        self.assertEqual(self.status_of(queued_lonely), "queued",
                         "alice is alone on her problem")
        self.assertEqual(self.status_of(queued_bob), "running",
                         "gomoku is a different problem and has a free slot")


class TestAbortReleasesTheGate(Base):
    """The order inside `on_result`: abort frees the gate, then promote, then start.

    This is the one ordering that is not interchangeable. `_promote` before the
    `_start_games` that aborts sees a full gate and does nothing; the abort then
    happens with no further step to act on it, and the queue waits forever.
    Probe E4 measured it: `alice aborted | bob queued`.
    """

    def test_aborting_a_match_lets_the_queued_match_run(self):
        # alice and bob are both in gomoku/main's pool, so bob needs no third
        # player -- but he must not be in a match of his own while he waits, or
        # `matches_one_active_per_user` rejects the second row.
        alice, bob = self.user("alice"), self.user("bob")
        doomed = self.match(alice, status="running")
        advance.run(self.cur, now=NOW, gate=1)   # one live game for the match

        # Two more failed evaluations, then the third arrives as the event.
        for expected in (1, 2):
            self.fail_next_game(doomed)
            self.assertEqual(len(self.records_of(doomed)), expected + 1)

        queued = self.match(bob)
        # The third failure: this event is where the abort and the promotion
        # both happen, and the order inside it decides whether bob runs.
        self.fail_next_game(doomed)

        self.assertEqual(self.status_of(doomed), "aborted")
        end_reason = self.cur.execute(
            "SELECT end_reason FROM matches WHERE id=?", (doomed,)).fetchone()[0]
        self.assertEqual(end_reason, "repeated_failure")
        self.assertEqual(self.status_of(queued), "running",
                         "the abort freed the gate; promote must see it free")
        self.assertEqual(len(self.records_of(queued)), 1,
                         "the promoted match needs its first game in the same event")

    def fail_next_game(self, match_id):
        """Finish this match's newest game with no verdict, as a crash does."""
        record_id = self.records_of(match_id)[-1]
        self.cur.execute(
            "UPDATE records SET state='finished' WHERE id=?", (record_id,))
        advance.on_result(self.cur, record_id=record_id, now=NOW, gate=1)


class TestFailedEvaluationAdvances(Base):
    """`ok:false` from the sandbox must advance the match, not just settle.

    `dispatch.api._failed` is the whole production path for a judge that
    crashes or is wall-killed. It marks the record finished with no verdict --
    and a finished game with no successor used to be repaired only by the
    one-second tick. With the tick removed the match would sit with nothing in
    flight, so these tests drive the same entry point the sandbox does.
    """

    TOKEN = "f" * 64

    def setUp(self):
        super().setUp()
        self.cur.execute(
            "INSERT INTO sandboxes (token_hash,label,created_at) VALUES (?,?,?)",
            (accounts.hash_token(self.TOKEN), "t", NOW))
        dispatch_api.configure(handlers={}, problems_dir=".",
                               advancers={"versus": advance.on_result})

    def test_a_failed_evaluation_creates_the_next_game(self):
        alice, bob, match_id, record_id = self.running_match_with_one_game()
        key = self.dispatch(record_id)

        status = dispatch_api.result(
            self.cur, token=self.TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "judge_crashed", "detail": "exit 1"}})

        self.assertEqual(status, "ok")
        self.assertEqual(len(self.records_of(match_id)), 2,
                         "a crashed game must be replaced without the tick")
        new_state = self.cur.execute(
            "SELECT state FROM records WHERE id=?",
            (self.records_of(match_id)[-1],)).fetchone()[0]
        self.assertEqual(new_state, "created")

    def test_three_failures_abort_the_match_through_the_event_path(self):
        """The streak ceiling used to be reachable only from the tick."""
        alice, bob, match_id, record_id = self.running_match_with_one_game()
        for _ in range(3):
            key = self.dispatch(self.records_of(match_id)[-1])
            dispatch_api.result(
                self.cur, token=self.TOKEN, now=NOW,
                body={"key": key, "ok": False,
                      "error": {"kind": "wall_killed", "detail": "expired"}})

        self.assertEqual(self.status_of(match_id), "aborted")
        self.assertEqual(
            self.cur.execute("SELECT end_reason FROM matches WHERE id=?",
                             (match_id,)).fetchone()[0],
            "repeated_failure")

    def test_a_missing_advancer_is_not_an_error(self):
        """A kind with no advancer is a normal state on the `ok:true` path; so here."""
        dispatch_api.configure(handlers={}, problems_dir=".", advancers={})
        alice, bob, match_id, record_id = self.running_match_with_one_game()
        key = self.dispatch(record_id)
        status = dispatch_api.result(
            self.cur, token=self.TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "judge_crashed", "detail": "exit 1"}})
        self.assertEqual(status, "ok")
        self.assertEqual(len(self.records_of(match_id)), 1,
                         "no advancer, so nothing was advanced")

    def dispatch(self, record_id):
        """Claim `record_id` the way /work would, returning its key.

        At every call site this is the match's only record still in 'created',
        so `claim` cannot pick a different one -- the assertion is there to
        make that premise fail loudly if a future test breaks it.
        """
        claimed = records.claim(
            self.cur, token=self.TOKEN, now=NOW,
            deadline=iso(60))
        self.assertEqual(claimed.id, record_id)
        return claimed.key


class TestTickIsolation(Base):
    """A versus failure must not stop dispatch from reclaiming its work."""

    def test_a_versus_failure_does_not_roll_back_the_reclaim(self):
        alice, bob, match_id, record_id = self.running_match_with_one_game()
        # Make the next game impossible in the way an organiser's DELETE
        # would: the rating row the pool query needs is gone.
        self.cur.execute("DELETE FROM ratings WHERE user_id=?", (bob,))
        # The record now holds a submission reference (L64), so the row has to
        # be cleared before the submission can go: deleting the program out
        # from under a game is exactly what the FK is there to stop.
        self.cur.execute(
            "UPDATE versus_records SET submission_b=NULL WHERE player_b=?", (bob,))
        self.cur.execute("DELETE FROM submissions WHERE user_id=?", (bob,))

        # An expired dispatch that the reclaim must return to the pool.
        self.cur.execute(
            "INSERT INTO records (problem_id,seed,files,players,state,key,"
            " sandbox_token_hash,dispatched_at,deadline_at,dispatches,created_at)"
            " VALUES ('gomoku','s','{}',2,'dispatched','k','t',?,?,1,?)",
            (iso(-600), iso(-300), iso(-700)))
        expired = self.cur.lastrowid

        scheduler.tick(self.conn, self._cfg(), now=NOW)

        state = self.cur.execute(
            "SELECT state FROM records WHERE id=?", (expired,)).fetchone()[0]
        self.assertEqual(state, "created",
                         "a versus failure rolled back the reclaim; every "
                         "expired evaluation would be stuck forever")

    def test_the_tick_still_advances_versus(self):
        """The tick remains the backstop: nothing must depend on an event."""
        alice = self.user("alice")
        match_id = self.match(alice)
        self.user("bob")
        # No event fires; only the tick runs.
        scheduler.tick(self.conn, self._cfg(), now=NOW)
        self.assertEqual(self.status_of(match_id), "running")

    def _cfg(self):
        from heurena_server import config
        return config.Config()


if __name__ == "__main__":
    unittest.main()

class TestNoVerdictThroughEventPath(Base):
    """D15/T15: non-refusal ok:false kinds produce a no-verdict game in versus
    and still advance the match through the event path."""

    TOKEN = "f" * 64

    def setUp(self):
        super().setUp()
        self.cur.execute(
            "INSERT INTO sandboxes (token_hash,label,created_at) VALUES (?,?,?)",
            (accounts.hash_token(self.TOKEN), "t", NOW))
        dispatch_api.configure(handlers={}, problems_dir=".",
                               advancers={"versus": advance.on_result})

    def dispatch(self, record_id):
        claimed = records.claim(
            self.cur, token=self.TOKEN, now=NOW, deadline=iso(60))
        self.assertEqual(claimed.id, record_id)
        return claimed.key

    def test_wall_killed_leaves_no_verdict_and_advances(self):
        alice, bob, match_id, record_id = self.running_match_with_one_game()
        key = self.dispatch(record_id)
        status = dispatch_api.result(
            self.cur, token=self.TOKEN, now=NOW,
            body={"key": key, "ok": False,
                  "error": {"kind": "wall_killed", "detail": "expired"}})
        self.assertEqual(status, "ok")
        row = self.cur.execute(
            "SELECT outcome, verdict FROM versus_records WHERE record_id=?",
            (record_id,)).fetchone()
        self.assertEqual(row, (None, None))
        self.assertEqual(len(self.records_of(match_id)), 2)
        for uid in (alice, bob):
            value = self.cur.execute(
                "SELECT value FROM ratings WHERE user_id=? AND problem_id='gomoku'",
                (uid,)).fetchone()[0]
            self.assertEqual(value, 1500)
