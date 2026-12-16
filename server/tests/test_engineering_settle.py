"""Settling one case, and advancing a submission.

The behaviour pinned here is the scoreboard's arithmetic:

* one case -> one row in `engineering_case_results`, and the submission's
  `score` is the sum;
* a bad outcome (X27) is a failed case, 0 points, **not** an unusable result --
  the opposite of versus;
* a submission whose every seed has answered is `done`, with the score summed
  from the detail, not from the running counter;
* a compile-failed probe turns the submission CE and leaves a single
  probe record behind (its `created` siblings are deleted, dispatched ones are
  not -- X25);
* a system-test case moves `st_*`, not the contest columns.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from engineering_base import EngineeringCase, NOW
from heurena_server.engineering import advance, judge, settle, store


def ok(score):
    return {"score": score, "reason": "ok", "tags": ["correct"]}


class TestOneCase(EngineeringCase):
    def test_one_case_writes_one_row_and_the_score(self):
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        rid = self.records_of(sid)[0][0]
        self.settle_record(rid, ok(12345))

        cases = store.case_results(self.cur, sid, phase="contest")
        self.assertEqual(cases, [{"index": 0, "verdict": "ok",
                                  "score": 12345}])
        row = store.submission(self.cur, sid)
        self.assertEqual(row["score"], 12345)
        self.assertEqual(row["cases_done"], 1)
        self.assertEqual(row["cases_failed"], 0)

    def test_the_total_is_the_sum_of_the_cases(self):
        sid = self.new_submission()
        pack = self.pack()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=NOW)
        running = 0
        for case_index, points in enumerate((10, 20, 30)):
            rid = self._record_for_index(sid, case_index)
            self.settle_record(rid, ok(points))
            running += points
            row = store.submission(self.cur, sid)
            self.assertEqual(row["score"], running)
            self.assertEqual(row["cases_done"], case_index + 1)

    def test_a_zero_score_with_a_reason_is_an_ok_case(self):
        """Contract §九: a uint32 score is legal, **including 0**. Only a
        missing/invalid score is `failed`. A valid 0 is `ok` with 0 points --
        the difference is the verdict, not the number."""
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        rid = self.records_of(sid)[0][0]
        self.settle_record(rid, {"score": 0, "reason": "no_placement"})
        cases = store.case_results(self.cur, sid, phase="contest")
        self.assertEqual(cases[0]["verdict"], "ok")
        self.assertEqual(cases[0]["score"], 0)
        self.assertEqual(store.submission(self.cur, sid)["cases_failed"], 0)

    def test_a_wrong_answer_is_ok_with_zero_points(self):
        """Contract §九: `score` present and valid -> `ok`, even at 0.

        The `failed` verdict is for an *invalid* answer (missing score, bad
        type, negative), not for a correct answer worth nothing. X27's "a
        failed case scores zero" is about the invalid ones.
        """
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        rid = self.records_of(sid)[0][0]
        self.settle_record(rid, {"score": 0, "reason": "wrong_answer"})
        cases = store.case_results(self.cur, sid, phase="contest")
        self.assertEqual(cases[0]["verdict"], "ok")
        self.assertEqual(cases[0]["score"], 0)
        self.assertEqual(store.submission(self.cur, sid)["cases_failed"], 0)

    def test_a_case_index_is_unique_and_a_duplicate_is_ignored(self):
        """A reclaimed-and-redispatched case settles once."""
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        rid = self.records_of(sid)[0][0]
        self.assertTrue(store.record_case(self.cur, sid, phase="contest",
                                          case_index=0, verdict="ok", score=5))
        self.assertFalse(store.record_case(self.cur, sid, phase="contest",
                                           case_index=0, verdict="ok", score=5))
        self.assertEqual(store.total_score(self.cur, sid, phase="contest"), 5)

    def _next_in_flight(self, sid):
        rows = self.records_of(sid)
        for rid, _index in rows:
            if self.state_of(rid) == "created":
                return rid
        raise AssertionError("nothing in flight")

    def _record_for_index(self, sid, index):
        for rid, case_index in self.records_of(sid):
            if case_index == index:
                return rid
        # The index has not been created yet; top up until it is.
        judge.top_up(self.cur, submission=store.submission(self.cur, sid),
                     pack=self.pack(), now=NOW)
        for rid, case_index in self.records_of(sid):
            if case_index == index:
                return rid
        raise AssertionError(f"case {index} was never created")


class TestBadOutcomes(EngineeringCase):
    """Every off-contract outcome is a failed case (X27)."""

    def _settle_with(self, outcome):
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        rid = self.records_of(sid)[0][0]
        settle.apply(self.cur, record_id=rid, outcome=outcome, now=NOW)
        return sid, rid

    def test_a_missing_score_is_failed(self):
        sid, _ = self._settle_with({"reason": "x"})
        self.assertEqual(
            store.case_results(self.cur, sid, phase="contest")[0]["verdict"],
            "failed")

    def test_a_negative_score_is_failed(self):
        sid, _ = self._settle_with({"score": -1, "reason": "x"})
        self.assertEqual(store.submission(self.cur, sid)["score"], 0)
        self.assertEqual(store.submission(self.cur, sid)["cases_failed"], 1)

    def test_a_score_above_uint32_is_failed(self):
        sid, _ = self._settle_with({"score": 2**32, "reason": "x"})
        self.assertEqual(store.submission(self.cur, sid)["cases_failed"], 1)

    def test_a_bool_score_is_failed(self):
        sid, _ = self._settle_with({"score": True, "reason": "x"})
        self.assertEqual(store.submission(self.cur, sid)["cases_failed"], 1)

    def test_a_missing_reason_is_failed(self):
        sid, _ = self._settle_with({"score": 100})
        self.assertEqual(store.submission(self.cur, sid)["cases_failed"], 1)

    def test_an_empty_reason_is_failed(self):
        sid, _ = self._settle_with({"score": 100, "reason": ""})
        self.assertEqual(store.submission(self.cur, sid)["cases_failed"], 1)

    def test_a_non_dict_outcome_is_failed(self):
        sid, _ = self._settle_with("not a dict")
        self.assertEqual(store.submission(self.cur, sid)["cases_failed"], 1)

    def test_settle_never_raises_unusable(self):
        """The versus handler raises; the engineering one must not (X27)."""
        from heurena_server.core.errors import UnusableOutcome
        try:
            self._settle_with({"garbage": True})
        except UnusableOutcome:
            self.fail("engineering must settle a bad outcome as a failed case")


class TestContestCompletion(EngineeringCase):
    def test_all_seeds_answered_marks_done_with_the_sum(self):
        sid = self.new_submission()
        pack = self.pack()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=NOW)
        points = 1
        while True:
            rows = self.records_of(sid)
            free = [rid for rid, _i in rows
                    if self.state_of(rid) == "created"]
            if not free:
                if not rows:
                    break
                # Everything created so far is finished; top up created more
                # through `on_result`. Look for any still-created record.
                if store.inflight(self.cur, sid, phase="contest") == 0 and \
                        len(rows) < len(pack.seeds):
                    judge.top_up(self.cur, submission=store.submission(
                        self.cur, sid), pack=pack, now=NOW)
                    continue
                if len(rows) == len(pack.seeds):
                    break
                continue
            self.settle_record(free[0], ok(points))
            points += 1

        row = store.submission(self.cur, sid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["cases_done"], len(pack.seeds))
        # Score equals the sum of the detail, which is the contract's rule.
        self.assertEqual(row["score"],
                         store.total_score(self.cur, sid, phase="contest"))

    def test_done_is_final_a_second_settle_does_not_move_it(self):
        """`WHERE status='evaluating'` makes the transition one-way."""
        sid = self.new_submission()
        store.set_status(self.cur, sid, status="done")
        self.assertFalse(
            store.set_status(self.cur, sid, status="done"))


class TestCompileFailure(EngineeringCase):
    def test_a_compiled_failed_probe_marks_the_submission_ce(self):
        """X25: the driver's `compileFailed` marker is CE, not a 0-point case."""
        sid = self.new_submission()
        pack = self.pack()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=NOW)
        rid = self.records_of(sid)[0][0]
        self.settle_record(
            rid,
            {"score": 0, "reason": "compile_failed",
             "compileFailed": {"a": "line 1: syntax error"}},
        )
        row = store.submission(self.cur, sid)
        self.assertEqual(row["status"], "compile_failed")
        self.assertIn("syntax error", row["compile_error"])
        self.assertEqual(row["cases_done"], 1)

    def test_a_ce_probe_creates_no_more_records(self):
        sid = self.new_submission()
        pack = self.pack()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=NOW)
        rid = self.records_of(sid)[0][0]
        self.settle_record(
            rid, {"score": 0, "reason": "compile_failed",
                  "compileFailed": {"a": "no"}})
        # Only the probe remains; nothing was topped up.
        self.assertEqual(len(self.records_of(sid)), 1)
        self.assertEqual(store.inflight(self.cur, sid, phase="contest"), 0)

    def test_a_compile_failure_deletes_only_created_siblings(self):
        """X25: a dispatched record may be running; deleting it orphans the
        answer already on its way back."""
        sid = self.new_submission()
        pack = self.pack()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=NOW)
        judge.top_up(self.cur, submission=store.submission(self.cur, sid),
                     pack=pack, now=NOW)
        rows = self.records_of(sid)
        probe = rows[0][0]
        # Dispatch one sibling so it is 'dispatched', not 'created'.
        from heurena_server.dispatch import record as records
        records.claim(self.cur, token="t" * 64, now=NOW,
                      deadline="2099-01-01T00:00:00Z")

        self.finish_record(probe)  # moves probe to 'finished'
        settle.apply(self.cur, record_id=probe,
                     outcome={"score": 0, "reason": "compile_failed",
                              "compileFailed": {"a": "no"}}, now=NOW)
        advance.on_result(self.cur, record_id=probe, now=NOW, gate=1)

        remaining = {rid: self.state_of(rid) for rid, _i in self.records_of(sid)}
        self.assertIn(probe, remaining)
        # No record is still 'created'; the dispatched one survives.
        self.assertNotIn("created", remaining.values())
        self.assertIn("dispatched", remaining.values())

    def test_the_reason_only_spelling_is_also_ce(self):
        """A judge that follows §九 literally may report `reason:
        compile_failed` without the driver's `compileFailed` map."""
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        rid = self.records_of(sid)[0][0]
        self.settle_record(rid, {"score": 0, "reason": "compile_failed"})
        self.assertEqual(store.submission(self.cur, sid)["status"],
                         "compile_failed")


class TestSystemPhase(EngineeringCase):
    def test_a_system_case_moves_the_st_columns(self):
        sid = self.new_submission()
        store.set_status(self.cur, sid, status="done")
        store.mark_pending_system(self.cur, sid)
        pack = self.pack()
        created = judge.create_records(
            self.cur, submission=store.submission(self.cur, sid),
            pack=pack, phase="system",
            seeds=pack.system_test, now=NOW, limit=4)
        self.assertEqual(len(created), len(pack.system_test))
        self.assertEqual(len(self.records_of(sid, phase="system")),
                         len(pack.system_test))
        rid, _index = self.records_of(sid, phase="system")[0]
        self.settle_record(rid, ok(50))
        row = store.submission(self.cur, sid)
        self.assertEqual(row["st_score"], 50)
        self.assertEqual(row["st_cases_done"], 1)
        self.assertEqual(row["score"], 0, "the contest score is untouched")
        self.assertEqual(row["status"], "done", "the contest status is untouched")


class TestFailureWithNoOutcome(EngineeringCase):
    def test_a_failed_evaluation_writes_evaluation_failed(self):
        """`ok:false` never reaches the handler; the advancer records
        evaluation_failed, and the submission enters the terminal state."""
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        rid = self.records_of(sid)[0][0]
        self.finish_record(rid)
        advance.on_result(self.cur, record_id=rid, now=NOW, gate=1)
        cases = store.case_results(self.cur, sid, phase="contest")
        self.assertEqual(
            cases, [{"index": 0, "verdict": "evaluation_failed", "score": 0}])
        row = store.submission(self.cur, sid)
        self.assertEqual(row["status"], "evaluation_failed")
        self.assertEqual(row["score"], 0)
        self.assertEqual(row["cases_done"], 0)
        self.assertEqual(row["cases_failed"], 0)

    def test_evaluation_failed_outcome_marks_verdict_and_does_not_score(self):
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        rid = self.records_of(sid)[0][0]
        self.settle_record(rid, {"evaluationFailed": True,
                                 "score": 999, "reason": "judge_error"})
        cases = store.case_results(self.cur, sid, phase="contest")
        self.assertEqual(
            cases, [{"index": 0, "verdict": "evaluation_failed", "score": 0}])
        row = store.submission(self.cur, sid)
        self.assertEqual(row["status"], "evaluation_failed")
        self.assertEqual(row["score"], 0)
        self.assertEqual(row["cases_done"], 0)
        self.assertEqual(row["cases_failed"], 0)

    def test_a_submission_in_evaluation_failed_does_not_issue_more_records(self):
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        rid = self.records_of(sid)[0][0]
        self.settle_record(rid, {"evaluationFailed": True, "reason": "x"})
        self.assertEqual(len(self.records_of(sid)), 1)
        self.assertEqual(store.inflight(self.cur, sid, phase="contest"), 0)


if __name__ == "__main__":
    import unittest
    unittest.main()


class TestEvaluationFailed(EngineeringCase):
    """D15/T1/T2/T4: evaluation failures are not player failures and are not retried."""

    def _start(self):
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        return sid

    def test_ok_false_then_advance_writes_evaluation_failed(self):
        sid = self._start()
        rid = self.records_of(sid)[0][0]
        self.finish_record(rid)
        advance.on_result(self.cur, record_id=rid, now=NOW, gate=1)
        self.assertEqual(
            store.case_results(self.cur, sid, phase="contest"),
            [{"index": 0, "verdict": "evaluation_failed", "score": 0}])
        row = store.submission(self.cur, sid)
        self.assertEqual(row["status"], "evaluation_failed")
        self.assertEqual(row["score"], 0)
        self.assertEqual(row["cases_done"], 0)
        self.assertEqual(row["cases_failed"], 0)

    def test_evaluation_failed_carries_truthy_marker_any_shape(self):
        for marker in (True, {"detail": "sim"}, 1):
            with self.subTest(marker=marker):
                sid = self._start()
                rid = self.records_of(sid)[0][0]
                settle.apply(self.cur, record_id=rid, outcome={
                    "evaluationFailed": marker, "score": 50, "reason": "ok",
                    "tags": ["x"]}, now=NOW)
                cases = store.case_results(self.cur, sid, phase="contest")
                self.assertEqual(cases[0]["verdict"], "evaluation_failed")
                self.assertEqual(cases[0]["score"], 0)
                self.assertEqual(
                    store.submission(self.cur, sid)["status"],
                    "evaluation_failed")
                self.assertEqual(store.read_tags(self.cur, sid), {})

    def test_a_falsy_marker_is_a_normal_outcome(self):
        sid = self._start()
        rid = self.records_of(sid)[0][0]
        settle.apply(self.cur, record_id=rid, outcome={
            "evaluationFailed": False, "score": 50, "reason": "ok"}, now=NOW)
        self.assertEqual(
            store.submission(self.cur, sid)["score"], 50)
        self.assertEqual(
            store.submission(self.cur, sid)["status"], "evaluating")

    def test_no_top_up_after_contest_evaluation_failure(self):
        sid = self._start()
        rid = self.records_of(sid)[0][0]
        self.finish_record(rid)
        advance.on_result(self.cur, record_id=rid, now=NOW, gate=1)
        self.assertEqual(len(self.records_of(sid)), 1)
        self.assertEqual(store.inflight(self.cur, sid, phase="contest"), 0)

    def test_contest_evaluation_failed_falls_off_live_ladder(self):
        good = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(
            self.cur, good), pack=self.pack(), now=NOW)
        store.set_status(self.cur, good, status="done")
        self.cur.execute(
            "UPDATE engineering_submissions SET score=10 WHERE id=?", (good,))
        bad = self._start()
        rid = self.records_of(bad)[0][0]
        settle.apply(self.cur, record_id=rid, outcome={
            "evaluationFailed": True, "reason": "x"}, now=NOW)
        advance.on_result(self.cur, record_id=rid, now=NOW, gate=1)
        rows = store.live_ladder(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual([r["submission_id"] for r in rows], [good])
        self.assertEqual(
            store.current_submission(
                self.cur, user_id=self.alice, problem_id=self.problem_id,
                track=self.track)["id"], good)

    def test_system_evaluation_failed_keeps_batch_incomplete(self):
        sid = self.new_submission()
        store.set_status(self.cur, sid, status="done")
        store.mark_pending_system(self.cur, sid)
        pack = self.pack()
        judge.create_records(self.cur, submission=store.submission(self.cur, sid),
                             pack=pack, phase="system",
                             seeds=pack.system_test, now=NOW, limit=4)
        rows = self.records_of(sid, phase="system")
        first = rows[0][0]
        settle.apply(self.cur, record_id=first, outcome={
            "evaluationFailed": True, "reason": "judge"}, now=NOW)
        advance.on_result(self.cur, record_id=first, now=NOW, gate=1)
        for rid, _i in self.records_of(sid, phase="system"):
            if self.state_of(rid) != "finished":
                self.settle_record(rid, {"score": 3, "reason": "ok"})
        row = store.submission(self.cur, sid)
        self.assertNotEqual(row["st_status"], "done")
        self.assertEqual(row["status"], "done")


class TestPlayerFailureVerdict(EngineeringCase):
    """§2.2: a player killed by a limit, crashed, or exiting at EOF gets
    verdict='failed' with 0 points and a casesFailed increment; a genuine
    wrong answer stays 'ok' at 0."""

    def _settle(self, outcome, *, index=0):
        self.cur.execute(
            "UPDATE records SET state='finished' WHERE state='created'")
        sid = self.new_submission()
        pack = self.pack()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=NOW)
        rid = self._record_for_index(sid, index, pack)
        self.settle_record(rid, outcome)
        return sid

    def _record_for_index(self, sid, index, pack):
        for rid, case_index in self.records_of(sid):
            if case_index == index:
                return rid
        judge.top_up(self.cur, submission=store.submission(self.cur, sid),
                     pack=pack, now=NOW)
        for rid, case_index in self.records_of(sid):
            if case_index == index:
                return rid
        raise AssertionError(f"case {index} was never created")

    def test_a_limit_kill_is_failed_with_zero_and_cases_failed(self):
        for reason in ("limit:cpu", "limit:wall", "limit:memory",
                       "crashed", "no_output", "player_eof"):
            with self.subTest(reason=reason):
                sid = self._settle({"score": 0, "reason": reason,
                                    "tags": ["wrong"]})
                self.assertEqual(
                    store.case_results(self.cur, sid, phase="contest")[0],
                    {"index": 0, "verdict": "failed", "score": 0})
                row = store.submission(self.cur, sid)
                self.assertEqual(row["cases_failed"], 1)
                self.assertEqual(row["cases_done"], 1)
                self.assertEqual(row["score"], 0)

    def test_a_reason_naming_a_limit_caps_a_nonzero_score_to_zero(self):
        sid = self._settle({"score": 5, "reason": "limit:wall"})
        self.assertEqual(
            store.case_results(self.cur, sid, phase="contest")[0],
            {"index": 0, "verdict": "failed", "score": 0})
        self.assertEqual(store.submission(self.cur, sid)["cases_failed"], 1)
        self.assertEqual(store.submission(self.cur, sid)["score"], 0)

    def test_a_genuine_wrong_answer_stays_ok_at_zero(self):
        for reason in ("wrong_answer", "incomplete", "dnf", "no_valid_lap",
                       "illegal_move", "ok"):
            with self.subTest(reason=reason):
                sid = self._settle({"score": 0, "reason": reason})
                self.assertEqual(
                    store.case_results(self.cur, sid, phase="contest")[0],
                    {"index": 0, "verdict": "ok", "score": 0})
                row = store.submission(self.cur, sid)
                self.assertEqual(row["cases_failed"], 0)
                self.assertEqual(row["cases_done"], 1)

    def test_a_limit_kill_in_system_phase_is_also_failed(self):
        self.cur.execute(
            "UPDATE records SET state='finished' WHERE state='created'")
        sid = self.new_submission()
        store.set_status(self.cur, sid, status="done")
        store.mark_pending_system(self.cur, sid)
        pack = self.pack()
        judge.create_records(self.cur, submission=store.submission(self.cur, sid),
                             pack=pack, phase="system",
                             seeds=pack.system_test, now=NOW, limit=4)
        rid, _index = self.records_of(sid, phase="system")[0]
        self.settle_record(rid, {"score": 0, "reason": "limit:wall"})
        cases = store.case_results(self.cur, sid, phase="system")
        self.assertEqual(cases[0]["verdict"], "failed")
        row = store.submission(self.cur, sid)
        self.assertEqual(row["st_cases_failed"], 1)
        self.assertEqual(row["st_score"], 0)
