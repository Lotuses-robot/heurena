"""One submission -> records: the probe (X25) and the in-flight limit (X26).

Two properties, both about *how many* records exist at once:

* **the probe**: a fresh contest submission gets exactly one record, seed 0,
  until that record answers. A code that does not build costs one compile, not
  150 (X25).
* **the limit**: at most four of one submission's records are in flight. The
  pipeline is topped up after each settle, so it stays full without ever
  exceeding four (X26).

The limit is counted through `engineering_jobs`, not by matching JSON in
`records.files` -- the spec's first sketch proposed the latter, which is fragile
and was replaced by a real key (X26's resolution).
"""

import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

import engineering_base as base
from engineering_base import EngineeringCase, NOW
from heurena_server.dispatch import record as records
from heurena_server.engineering import judge, store


class TestProbe(EngineeringCase):
    def test_a_fresh_submission_gets_one_record_only(self):
        """X25: the first record is the compile probe, seed 0."""
        sid = self.new_submission()
        created = judge.start_contest(
            self.cur, submission=store.submission(self.cur, sid),
            pack=self.pack(), now=NOW)
        self.assertEqual(len(created), 1, "only the probe is created")
        rows = self.records_of(sid)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], 0, "the probe is case index 0")
        seed = self.cur.execute(
            "SELECT seed FROM records WHERE id=?", (rows[0][0],)).fetchone()[0]
        self.assertEqual(seed, "0", "the probe runs the pack's first seed")

    def test_the_rest_wait_for_the_probe(self):
        """Nothing beyond seed 0 exists until the probe is settled."""
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        self.assertEqual(len(self.records_of(sid)), 1)

    def test_a_pack_with_no_seeds_creates_nothing(self):
        """`load_pack` refuses a seedless pack, but a hand-edited row is
        reachable; creating zero records must not crash the submit path."""
        sid = self.new_submission()
        pack = self.pack()
        # Build a stand-in with empty seeds without touching disk.
        class Empty:
            seeds = ()
            id = "eng"
        created = judge.start_contest(
            self.cur, submission=store.submission(self.cur, sid),
            pack=Empty(), now=NOW)
        self.assertEqual(created, [])


class TestLimit(EngineeringCase):
    def test_top_up_stops_at_four(self):
        """X26: at most N=4 records in flight for one submission."""
        sid = self.new_submission()
        pack = self.pack()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=NOW)
        # The probe (seed 0) is in flight. Top up: 0 is not finished, so it
        # adds 1, 2, 3 and stops at four.
        judge.top_up(self.cur, submission=store.submission(self.cur, sid),
                     pack=pack, now=NOW)
        self.assertEqual(len(self.records_of(sid)), 4)
        self.assertEqual(
            store.inflight(self.cur, sid, phase="contest"), 4)

    def test_top_up_never_creates_a_fifth(self):
        sid = self.new_submission()
        pack = self.pack()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=NOW)
        judge.top_up(self.cur, submission=store.submission(self.cur, sid),
                     pack=pack, now=NOW)
        judge.top_up(self.cur, submission=store.submission(self.cur, sid),
                     pack=pack, now=NOW)
        self.assertEqual(len(self.records_of(sid)), 4)

    def test_a_settled_case_makes_room_for_the_next(self):
        """After one finishes, top-up adds the next seed -- still at most four."""
        sid = self.new_submission()
        pack = self.pack()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=NOW)
        judge.top_up(self.cur, submission=store.submission(self.cur, sid),
                     pack=pack, now=NOW)
        first_record = self.records_of(sid)[0][0]

        # Finish seed 0. Now three are in flight, so one more can start.
        self.settle_record(first_record, {"score": 1, "reason": "ok"})
        indices = [case for _rid, case in self.records_of(sid)]
        self.assertIn(4, indices, "seed 4 was created to refill the pipeline")
        self.assertEqual(
            store.inflight(self.cur, sid, phase="contest"), 4)

    def test_it_never_creates_more_records_than_seeds(self):
        """Five seeds, four at a time, and no phantom sixth."""
        sid = self.new_submission()
        pack = self.pack()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=pack, now=NOW)
        for _ in range(10):
            judge.top_up(self.cur, submission=store.submission(self.cur, sid),
                         pack=pack, now=NOW)
            rows = self.records_of(sid)
            if store.inflight(self.cur, sid, phase="contest") == 0:
                break
            # Settle one to make room.
            free = [rid for rid, _i in rows
                    if self.state_of(rid) in ("created", "dispatched")]
            if free:
                self.settle_record(free[0], {"score": 1, "reason": "ok"})
        indices = [case for _rid, case in self.records_of(sid)]
        self.assertEqual(indices, [0, 1, 2, 3, 4], "each seed once, no more")


class TestJobMapping(EngineeringCase):
    def test_every_record_has_a_job_row(self):
        sid = self.new_submission()
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        rid, case_index = self.records_of(sid)[0]
        located = store.case_index_of_record(self.cur, rid)
        self.assertEqual(located, (sid, 0, "contest"))

    def test_a_record_with_no_job_reads_none(self):
        """A versus record shares `records`; an engineering advancer must not
        claim it."""
        rid = records.create(self.cur, problem_id=self.problem_id, seed="x",
                             files={"player_a.py": "code"}, players=2, now=NOW)
        self.assertIsNone(store.case_index_of_record(self.cur, rid))


if __name__ == "__main__":
    import unittest
    unittest.main()
