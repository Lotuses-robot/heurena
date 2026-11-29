"""The final board: frozen once, ranked at freeze time, a different quantity.

Three properties that make it a separate table rather than a view over the
live ladder:

* its scores come from the system-test re-run, not the contest run;
* its rank is computed and stored at freeze time, so a later change to the
  contest table cannot move a published number;
* only submissions whose system run finished appear -- a player still being
  re-run when the deadline passes is frozen out, not guessed at (X46).
"""

import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from engineering_base import EngineeringCase, NOW
from heurena_server.engineering import api, store


class FinalCase(EngineeringCase):
    def add(self, user_id, *, score=0, st_status="done", st_score=None,
            cases_failed=0, code=None):
        sid = self.new_submission(
            user_id, code=code or f"c-{user_id}-{st_score}-{st_status}")
        self.cur.execute(
            "UPDATE engineering_submissions SET status='done', score=?,"
            " st_status=?, st_score=?, st_cases_failed=?, cases_failed=?"
            " WHERE id=?",
            (score, st_status, st_score, cases_failed, cases_failed, sid))
        return sid


class TestFreeze(FinalCase):
    def test_freeze_copies_the_system_score_not_the_contest_one(self):
        sid = self.add(self.alice, score=100, st_status="done", st_score=9999)
        store.freeze_final(self.cur, problem_id=self.problem_id,
                           track=self.track, now=NOW)
        rows = store.final_rows(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["score"], 9999)
        self.assertEqual(rows[0]["submission_id"], sid)

    def test_only_done_system_runs_are_frozen(self):
        self.add(self.alice, st_status="done", st_score=100)
        self.add(self.bob, st_status="running", st_score=None)
        self.add(self.carol, st_status="pending", st_score=None)
        store.freeze_final(self.cur, problem_id=self.problem_id,
                           track=self.track, now=NOW)
        rows = store.final_rows(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual(len(rows), 1, "running and pending are not final")

    def test_rank_is_fixed_at_freeze_time(self):
        """A score that changes after the freeze must not move the board."""
        alice = self.add(self.alice, st_status="done", st_score=100)
        bob = self.add(self.bob, st_status="done", st_score=50)
        store.freeze_final(self.cur, problem_id=self.problem_id,
                           track=self.track, now=NOW)
        # Change the contest score underneath the frozen board.
        self.cur.execute(
            "UPDATE engineering_submissions SET score=999999 WHERE id=?",
            (bob,))
        rows = store.final_rows(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual([(r["rank"], r["score"]) for r in rows],
                         [(1, 100), (2, 50)])

    def test_freezing_twice_does_not_duplicate(self):
        self.add(self.alice, st_status="done", st_score=100)
        store.freeze_final(self.cur, problem_id=self.problem_id,
                           track=self.track, now=NOW)
        store.freeze_final(self.cur, problem_id=self.problem_id,
                           track=self.track, now=NOW)
        rows = store.final_rows(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual(len(rows), 1)

    def test_ties_share_a_rank(self):
        self.add(self.alice, st_status="done", st_score=100)
        self.add(self.bob, st_status="done", st_score=100)
        self.add(self.carol, st_status="done", st_score=50)
        store.freeze_final(self.cur, problem_id=self.problem_id,
                           track=self.track, now=NOW)
        rows = store.final_rows(
            self.cur, problem_id=self.problem_id, track=self.track)
        self.assertEqual([r["rank"] for r in rows], [1, 1, 3])


class TestFinalPayload(FinalCase):
    def test_absent_when_the_pack_has_no_system_test(self):
        # Rewrite the pack without a systemTest block.
        import json
        path = os.path.join(self.pack_dir, "meta.json")
        with open(path, encoding="utf-8") as f:
            meta = json.load(f)
        del meta["systemTest"]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)

        payload = api.final_ladder(
            self.cur, user_id=None, problem_id=self.problem_id,
            track=self.track)
        self.assertEqual(payload, {"status": "absent"})

    def test_pending_before_the_system_test_finishes(self):
        self.add(self.alice, st_status="done", st_score=100)
        payload = api.final_ladder(
            self.cur, user_id=None, problem_id=self.problem_id,
            track=self.track)
        self.assertEqual(payload["status"], "pending")
        self.assertEqual(payload["items"], [])

    def test_done_after_the_state_row_says_ended(self):
        self.add(self.alice, st_status="done", st_score=100)
        self._mark_ended()
        store.freeze_final(self.cur, problem_id=self.problem_id,
                           track=self.track, now=NOW)
        payload = api.final_ladder(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track=self.track)
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["items"][0]["score"], 100)
        self.assertEqual(payload["me"], {"rank": 1, "score": 100})

    def _mark_ended(self):
        self.cur.execute(
            "INSERT INTO engineering_problem_state"
            " (problem_id, phase, system_test_started_at,"
            "  system_test_done_at, system_test_deadline_at)"
            " VALUES (?, 'ended', ?, ?, ?)",
            (self.problem_id, NOW, NOW, NOW))


if __name__ == "__main__":
    import unittest
    unittest.main()
