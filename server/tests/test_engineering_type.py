"""The type object: on_load, the end-time event, and the phase it reports.

The end-time event is a state machine that runs for hours, so each edge is a
place a restart or a deadline can leave the problem stuck:

    no phase row          -> start the test (records + row, one transaction)
    row says 'ended'      -> done, drop the event
    no records out        -> freeze, mark ended, drop the event
    deadline passed       -> freeze what is there, mark ended (X46)

**X41 is the one that costs the most if it breaks:** the phase row and the
records it announces must be written in the same transaction, or a restart
re-dispatches three thousand cases. `test_a_second_on_end_does_not_recreate_records`
is the property, and it is the reason `scheduler.fire_one` owns the
transaction.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from engineering_base import EngineeringCase, NOW, write_pack
from heurena_server import config, scheduler
from heurena_server.core import clock, events
from heurena_server.engineering import store
from heurena_server.engineering import type as engineering_type


END = "2027-01-01T00:00:00Z"


class TypeCase(EngineeringCase):
    def pack_obj(self):
        return self.pack()

    def mark_done_submission(self, user_id=None):
        """A contest-complete submission, ready for a system batch."""
        sid = self.new_submission(user_id)
        self.cur.execute(
            "UPDATE engineering_submissions SET status='done' WHERE id=?", (sid,))
        return sid


class TestOnLoad(TypeCase):
    def test_on_load_registers_one_event_at_ends_at(self):
        events.reset()
        engineering_type.on_load(
            self.cur, pack=self.pack_obj(), now=NOW)
        pending = events.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].when, END)
        self.assertEqual(pending[0].problem_id, self.problem_id)


class TestPhase(TypeCase):
    def test_no_state_row_is_ongoing(self):
        phases = engineering_type.track_phases(
            self.cur, problem_id=self.problem_id, now=NOW)
        self.assertEqual(phases, {"main": "ongoing"})

    def test_a_state_row_in_ending_reads_ending(self):
        self.cur.execute(
            "INSERT INTO engineering_problem_state (problem_id, phase)"
            " VALUES (?, 'ending')", (self.problem_id,))
        phases = engineering_type.track_phases(
            self.cur, problem_id=self.problem_id, now=NOW)
        self.assertEqual(phases, {"main": "ending"})

    def test_a_state_row_in_ended_reads_ended(self):
        self.cur.execute(
            "INSERT INTO engineering_problem_state (problem_id, phase)"
            " VALUES (?, 'ended')", (self.problem_id,))
        phases = engineering_type.track_phases(
            self.cur, problem_id=self.problem_id, now=NOW)
        self.assertEqual(phases, {"main": "ended"})

    def test_an_unknown_problem_answers_empty(self):
        self.assertEqual(
            engineering_type.track_phases(self.cur, problem_id="nope", now=NOW),
            {})


class TestOnEnd(TypeCase):
    def test_the_first_call_starts_the_system_test(self):
        self.mark_done_submission(self.alice)
        done = engineering_type.on_end(
            self.cur, problem_id=self.problem_id, now=END)
        self.assertFalse(done, "still running after the start")
        state = store.problem_state(self.cur, self.problem_id)
        self.assertIsNotNone(state)
        self.assertEqual(state["phase"], "ending")
        self.assertEqual(state["system_test_started_at"], END)
        self.assertIsNotNone(state["system_test_deadline_at"])

    def test_the_deadline_is_ends_at_plus_the_timeout(self):
        """X46: the deadline is written once at start, from the pack's timeout."""
        self.mark_done_submission(self.alice)
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        state = store.problem_state(self.cur, self.problem_id)
        # The test meta has no timeoutMs -> the default, six hours.
        expected = clock.plus(
            END, seconds=engineering_type.DEFAULT_SYSTEM_TEST_TIMEOUT_SECONDS)
        self.assertEqual(state["system_test_deadline_at"], expected)

    def test_a_pack_timeout_overrides_the_default(self):
        self._rewrite_pack(systemTest={"seeds": ["1", "2"], "timeoutMs": 60000})
        self.mark_done_submission(self.alice)
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        state = store.problem_state(self.cur, self.problem_id)
        self.assertEqual(state["system_test_deadline_at"],
                         clock.plus(END, seconds=60))

    def test_the_system_batch_is_created_for_the_last_non_ce_submission(self):
        sid = self.mark_done_submission(self.alice)
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        rows = self.records_of(sid, phase="system")
        # Four at a time (X26), out of three system seeds -> all three.
        self.assertEqual(len(rows), 3)
        seeds = [self.cur.execute(
            "SELECT seed FROM records WHERE id=?", (rid,)).fetchone()[0]
            for rid, _i in rows]
        self.assertEqual(seeds, ["10", "11", "12"])

    def test_a_player_who_only_failed_to_compile_gets_no_batch(self):
        sid = self.new_submission(self.alice)
        self.cur.execute(
            "UPDATE engineering_submissions SET status='compile_failed'"
            " WHERE id=?", (sid,))
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        self.assertEqual(self.records_of(sid, phase="system"), [])

    def test_a_submission_after_ends_at_is_not_re_run(self):
        """X19: a late submission scores on the live board but not the final."""
        sid = self.new_submission(self.alice, now="2027-02-01T00:00:00Z")
        self.cur.execute(
            "UPDATE engineering_submissions SET status='done' WHERE id=?", (sid,))
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        self.assertEqual(self.records_of(sid, phase="system"), [])

    def test_a_submission_still_evaluating_is_skipped_at_start(self):
        """`scheduled`: the contest run has not finished, so no batch yet."""
        sid = self.new_submission(self.alice)
        # status is 'evaluating' by default.
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        self.assertEqual(self.records_of(sid, phase="system"), [])
        self.assertIsNone(store.submission(self.cur, sid)["st_status"])

    # ── X41 restart safety ────────────────────────────────────────────────────

    def test_a_second_on_end_does_not_recreate_records(self):
        """X41: calling twice (as a restart would) creates no second batch."""
        sid = self.mark_done_submission(self.alice)
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        first = len(self.records_of(sid, phase="system"))
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        self.assertEqual(len(self.records_of(sid, phase="system")), first,
                         "the second call saw the state row and did nothing")

    def test_two_full_load_and_end_cycles_do_not_duplicate(self):
        """The batch's required "restart" test: load + end, twice, same DB."""
        self.mark_done_submission(self.alice)
        events.reset()
        engineering_type.on_load(self.cur, pack=self.pack_obj(), now=NOW)
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        total_after_first = self.cur.execute(
            "SELECT COUNT(*) FROM records WHERE problem_id=?",
            (self.problem_id,)).fetchone()[0]

        # A restart rebuilds the registry and fires the event again.
        events.reset()
        engineering_type.on_load(self.cur, pack=self.pack_obj(), now=NOW)
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)

        total_after_second = self.cur.execute(
            "SELECT COUNT(*) FROM records WHERE problem_id=?",
            (self.problem_id,)).fetchone()[0]
        self.assertEqual(total_after_first, total_after_second,
                         "a restart must not re-dispatch the system test")

    # ── finish ───────────────────────────────────────────────────────────────

    def test_no_records_out_means_done(self):
        """With no eligible submission, the first end call starts and the
        second sees nothing running and finishes."""
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        done = engineering_type.on_end(self.cur, problem_id=self.problem_id,
                                       now=END)
        self.assertTrue(done)
        state = store.problem_state(self.cur, self.problem_id)
        self.assertEqual(state["phase"], "ended")
        self.assertEqual(state["system_test_done_at"], END)

    def test_ended_freezes_the_final_board(self):
        sid = self.mark_done_submission(self.alice)
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        # Finish every system record so the next call can end.
        self._finish_all_system_records(sid)
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        rows = store.final_rows(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["submission_id"], sid)

    def test_an_ended_event_answers_true_immediately(self):
        self.cur.execute(
            "INSERT INTO engineering_problem_state (problem_id, phase)"
            " VALUES (?, 'ended')", (self.problem_id,))
        self.assertTrue(engineering_type.on_end(
            self.cur, problem_id=self.problem_id, now=END))

    def test_a_run_still_evaluating_keeps_the_event_polling(self):
        """`scheduled`: a submission is still being scored at `endsAt`.

        The system test has no batch for it yet, so `_system_test_done` must
        not answer "done" and freeze the board out from under it.
        """
        self.new_submission(self.alice)   # status='evaluating'
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        done = engineering_type.on_end(self.cur, problem_id=self.problem_id,
                                       now=END)
        self.assertFalse(done, "a still-running contest holds the wind-down")
        self.assertEqual(
            store.problem_state(self.cur, self.problem_id)["phase"], "ending")

    def test_a_run_that_finishes_after_ends_at_gets_a_system_batch(self):
        """The `scheduled` submission is given its batch when its contest run
        finishes -- `advance._finish_contest` is that path."""
        sid = self.new_submission(self.alice)   # evaluating
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)

        # Now finish the contest run, as a settle would.
        pack = self.pack_obj()
        from heurena_server.engineering import judge
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=END)
        # Drive every contest case to done.
        from heurena_server.dispatch import record as records
        from heurena_server.engineering import advance, settle
        for _round in range(len(pack.seeds)):
            rid = self._first_created(sid, "contest")
            if rid is None:
                break
            records.claim(self.cur, token="t" * 64, now=END,
                          deadline="2099-01-01T00:00:00Z")
            self.cur.execute("SELECT key FROM records WHERE id=?", (rid,))
            key = self.cur.fetchone()[0]
            records.finish(self.cur, key=key, now=END)
            settle.apply(self.cur, record_id=rid,
                         outcome={"score": 1, "reason": "ok"}, now=END)
            advance.on_result(self.cur, record_id=rid, now=END, gate=1)

        self.assertEqual(store.submission(self.cur, sid)["status"], "done")
        self.assertIsNotNone(store.submission(self.cur, sid)["st_status"])
        self.assertGreater(len(self.records_of(sid, phase="system")), 0,
                           "the late-finishing run got its system batch")

    def _first_created(self, sid, phase):
        for rid, _index in self.records_of(sid, phase=phase):
            if self.state_of(rid) == "created":
                return rid
        return None

    # ── X46 deadline ─────────────────────────────────────────────────────────

    def test_a_passed_deadline_forces_the_finish(self):
        """X46: an unfinished run must not sit in `ending` for ever."""
        sid = self.mark_done_submission(self.alice)
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        state = store.problem_state(self.cur, self.problem_id)
        deadline = state["system_test_deadline_at"]
        # One second past the deadline, with records still in flight.
        self.assertGreater(
            store.inflight(self.cur, sid, phase="system"), 0)
        done = engineering_type.on_end(
            self.cur, problem_id=self.problem_id,
            now=clock.plus(deadline, seconds=1))
        self.assertTrue(done)
        self.assertEqual(
            store.problem_state(self.cur, self.problem_id)["phase"], "ended")
        # The unfinished submissions are marked done with their partial score.
        self.assertEqual(
            store.submission(self.cur, sid)["st_status"], "done")

    def test_a_missing_case_is_absent_not_zero(self):
        """X46: a case that never came back has no row -- its score is missing,
        not zero. The final board is built from what arrived."""
        sid = self.mark_done_submission(self.alice)
        engineering_type.on_end(self.cur, problem_id=self.problem_id, now=END)
        state = store.problem_state(self.cur, self.problem_id)
        # Finish one system case, then jump past the deadline.
        rid = self.records_of(sid, phase="system")[0][0]
        self._settle_system(rid, {"score": 7, "reason": "ok"})
        engineering_type.on_end(
            self.cur, problem_id=self.problem_id,
            now=clock.plus(state["system_test_deadline_at"], seconds=1))
        cases = store.case_results(self.cur, sid, phase="system")
        self.assertEqual(len(cases), 1, "only the case that answered is stored")
        rows = store.final_rows(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual(rows[0]["score"], 7)

    # ── helpers ──────────────────────────────────────────────────────────────

    def _finish_all_system_records(self, sid):
        for rid, _index in self.records_of(sid, phase="system"):
            if self.state_of(rid) == "created":
                self._settle_system(rid, {"score": 1, "reason": "ok"})

    def _settle_system(self, rid, outcome):
        from heurena_server.dispatch import record as records
        from heurena_server.engineering import advance, settle
        records.claim(self.cur, token="t" * 64, now=NOW,
                      deadline="2099-01-01T00:00:00Z")
        cur2 = self.cur
        cur2.execute("SELECT key FROM records WHERE id=?", (rid,))
        key = cur2.fetchone()[0]
        records.finish(cur2, key=key, now=NOW)
        settle.apply(cur2, record_id=rid, outcome=outcome, now=NOW)
        advance.on_result(cur2, record_id=rid, now=NOW, gate=1)

    def _rewrite_pack(self, **overrides):
        write_pack(self.problems_dir, self.problem_id, **overrides)


class TestSchedulerIntegration(TypeCase):
    """The event runs through `scheduler.tick`, not just `on_end` directly."""

    def test_the_tick_starts_the_system_test(self):
        self.mark_done_submission(self.alice)
        events.reset()
        engineering_type.on_load(self.cur, pack=self.pack_obj(), now=NOW)
        # The scheduler fires events whose time has come.
        scheduler.tick(self.conn, config.Config(), now=END)
        state = store.problem_state(self.cur, self.problem_id)
        self.assertIsNotNone(state, "the event fired on the tick")
        # A second tick runs on_end again; it does not duplicate records.
        n = self.cur.execute(
            "SELECT COUNT(*) FROM records WHERE problem_id=?",
            (self.problem_id,)).fetchone()[0]
        scheduler.tick(self.conn, config.Config(), now=END)
        self.assertEqual(
            self.cur.execute("SELECT COUNT(*) FROM records WHERE problem_id=?",
                             (self.problem_id,)).fetchone()[0], n)

    def test_the_event_keeps_polling_until_done(self):
        self.mark_done_submission(self.alice)
        events.reset()
        engineering_type.on_load(self.cur, pack=self.pack_obj(), now=NOW)
        scheduler.tick(self.conn, config.Config(), now=END)
        self.assertEqual(len(events.pending()), 1, "still polling")
        # Force the deadline: the next tick must finish and drop the event.
        state = store.problem_state(self.cur, self.problem_id)
        scheduler.tick(
            self.conn, config.Config(),
            now=clock.plus(state["system_test_deadline_at"], seconds=1))
        self.assertEqual(events.pending(), [], "finished, so dropped")


if __name__ == "__main__":
    import unittest
    unittest.main()
