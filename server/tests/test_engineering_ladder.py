"""The live ladder: every player's last non-CE submission, ranked (X16).

The rules the contract fixes and these tests pin:

* only the **last** submission per player is on it, not their best;
* a compile failure does not remove a player who has an earlier good one --
  their earlier row is still their last non-CE one;
* a player whose every submission is CE has no row -- they did not submit
  anything that ran;
* equal scores share a rank and the next rank skips (`1, 1, 3`).
"""

import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from engineering_base import EngineeringCase, NOW
from heurena_server.engineering import api, store


class LadderCase(EngineeringCase):
    def add(self, user_id, *, score, status="done", code=None,
            submitted_at=NOW, cases_failed=0):
        """A submission row already in its final state, no records needed."""
        sid = self.new_submission(
            user_id, code=code or f"code-{user_id}-{score}-{status}",
            now=submitted_at)
        cur = self.cur
        cur.execute(
            "UPDATE engineering_submissions SET status=?, score=?,"
            " cases_done=?, cases_failed=? WHERE id=?",
            (status, score, 5 if status == "done" else 1, cases_failed, sid))
        return sid


class TestMembership(LadderCase):
    def test_only_the_last_submission_is_shown(self):
        early = self.add(self.alice, score=100)
        late = self.add(self.alice, score=50)
        rows = store.live_ladder(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual([r["submission_id"] for r in rows], [late])

    def test_a_compile_failure_after_a_good_run_keeps_the_good_run(self):
        good = self.add(self.alice, score=100)
        self.add(self.alice, score=0, status="compile_failed")
        rows = store.live_ladder(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual([r["submission_id"] for r in rows], [good])

    def test_a_player_who_only_ever_failed_to_compile_is_absent(self):
        self.add(self.alice, score=0, status="compile_failed")
        rows = store.live_ladder(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual(rows, [])

    def test_a_zero_score_that_ran_is_on_the_board(self):
        """X15: 0 is a real result, not an absence."""
        sid = self.add(self.alice, score=0, cases_failed=5)
        rows = store.live_ladder(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual([r["submission_id"] for r in rows], [sid])

    def test_a_submission_still_evaluating_is_not_on_the_board(self):
        """Contract §二: a partial sum "只在这里出现，不进榜".

        The difference is visible while the first case is running: with a
        filter of `<> 'compile_failed'` the player would appear at rank 1 on
        one case of five hundred and slide down as the rest arrived.
        """
        self.add(self.alice, score=0, status="evaluating")
        rows = store.live_ladder(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual(rows, [], "an unfinished run has no score yet")

    def test_an_evaluating_submission_does_not_hide_the_previous_one(self):
        """The last *finished* run is the one that counts while another runs.

        Same rule as the CE case above: a submission that has not produced a
        score cannot displace one that has.
        """
        good = self.add(self.alice, score=100)
        self.add(self.alice, score=0, status="evaluating")
        rows = store.live_ladder(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual([r["submission_id"] for r in rows], [good])

    def test_ranking_is_by_score_descending(self):
        self.add(self.bob, score=50)
        self.add(self.alice, score=100)
        self.add(self.carol, score=10)
        rows = store.live_ladder(
            self.cur, problem_id=self.problem_id, track=self.track)
        store.assign_ranks(rows)
        self.assertEqual([r["user_id"] for r in rows],
                         [self.alice, self.bob, self.carol])
        self.assertEqual([r["rank"] for r in rows], [1, 2, 3])

    def test_equal_scores_share_a_rank_and_the_next_skips(self):
        self.add(self.alice, score=100)
        self.add(self.bob, score=100)
        self.add(self.carol, score=50)
        rows = store.live_ladder(
            self.cur, problem_id=self.problem_id, track=self.track)
        store.assign_ranks(rows)
        self.assertEqual([r["rank"] for r in rows], [1, 1, 3])


class TestLadderPayload(LadderCase):
    def test_the_payload_has_the_contract_shape(self):
        self.add(self.alice, score=100, cases_failed=2)
        payload = api.ladder(self.cur, user_id=self.alice,
                             problem_id=self.problem_id, track=self.track)
        self.assertEqual(payload["status"], "ongoing")
        row = payload["items"][0]
        self.assertEqual(
            set(row),
            {"rank", "username", "score", "submissionId", "submittedAt",
             "language", "codeHash", "casesFailed"},
            "the contract fixes the row's keys exactly")
        self.assertEqual(row["username"], "alice")
        self.assertEqual(row["casesFailed"], 2)
        self.assertEqual(payload["me"], {"rank": 1, "score": 100})

    def test_me_is_null_when_i_am_not_on_the_board(self):
        self.add(self.alice, score=100)
        payload = api.ladder(self.cur, user_id=self.bob,
                             problem_id=self.problem_id, track=self.track)
        self.assertIsNone(payload["me"])

    def test_anonymous_me_is_null(self):
        self.add(self.alice, score=100)
        payload = api.ladder(self.cur, user_id=None,
                             problem_id=self.problem_id, track=self.track)
        self.assertIsNone(payload["me"])

    def test_the_three_real_data_rules_together(self):
        """The batch's three required "real data" checks, on one board:
        1. three submissions -> only the last
        2. a CE submission does not disturb the earlier row
        """
        self.add(self.alice, score=10)
        self.add(self.alice, score=20)
        last_good = self.add(self.alice, score=30)
        self.add(self.alice, score=0, status="compile_failed")
        rows = store.live_ladder(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual([r["submission_id"] for r in rows], [last_good])
        self.assertEqual(rows[0]["score"], 30)
