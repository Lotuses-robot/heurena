"""Only the latest submission keeps its `data` (X52).

Every submission keeps its rows, its score and its per-case results (X9).
What a new submission prunes is `engineering_case_data` alone: the rendering
material of the program it replaced. These tests pin the boundary of that
delete -- which submission it spares, which it prunes, and what it must not
touch.

The pruning runs inside `api.submit`'s transaction. Driving `store.submit`
directly in most tests keeps the assertion about the SQL; one test goes
through the real submit path so the wiring itself is checked.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from engineering_base import EngineeringCase, NOW
from heurena_server.engineering import api, store


class PruneCase(EngineeringCase):
    def _data(self, submission_id, *, case_index=0, value=None):
        return store.case_data(
            self.cur, submission_id, phase="contest", case_index=case_index)

    def _give_data(self, submission_id, *, case_index=0, value=None):
        self.assertTrue(store.record_case(
            self.cur, submission_id, phase="contest",
            case_index=case_index, verdict="ok", score=1))
        self.assertTrue(store.record_case_data(
            self.cur, submission_id, phase="contest",
            case_index=case_index, data=value or {"s": submission_id}))

    def _submit(self, user_id, *, code, track=None, problem_id=None):
        return store.submit(
            self.cur, user_id=user_id,
            problem_id=problem_id or self.problem_id,
            track=track or self.track,
            code=code, language="python", now=NOW)


class TestPrune(PruneCase):
    def test_a_newer_submission_prunes_the_older_one(self):
        first = self._submit(self.alice, code="a\n")
        self._give_data(first)
        second = self._submit(self.alice, code="b\n")
        store.prune_superseded_case_data(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track=self.track)
        self.assertIsNone(self._data(first))
        self.assertIsNotNone(store.submission(self.cur, first),
                             "the submission row survives")

    def test_the_new_submission_itself_is_spared(self):
        """The prune runs after the new row exists, so MAX(id) is the new one."""
        first = self._submit(self.alice, code="a\n")
        self._give_data(first)
        second = self._submit(self.alice, code="b\n")
        store.prune_superseded_case_data(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track=self.track)
        self._give_data(second, value={"second": True})
        self.assertEqual(self._data(second), {"second": True})

    def test_a_compile_failure_does_not_prune_and_is_pruned(self):
        """A CE submission is not the latest, so it neither replaces what came
        before it nor keeps data of its own."""
        done = self._submit(self.alice, code="a\n")
        store.set_status(self.cur, done, status="done")
        self._give_data(done, value={"kept": True})
        ce = self._submit(self.alice, code="broken\n")
        store.set_status(self.cur, ce, status="compile_failed")
        self._give_data(ce, value={"probe": True})

        store.prune_superseded_case_data(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track=self.track)
        self.assertEqual(self._data(done), {"kept": True},
                         "a CE submission does not supersede the last good one")
        self.assertIsNone(self._data(ce),
                          "the CE probe's own data is pruned")

    def test_a_player_with_only_compile_failures_keeps_nothing(self):
        """No non-CE row means no "latest" to spare: every row is pruned."""
        ce = self._submit(self.alice, code="broken\n")
        store.set_status(self.cur, ce, status="compile_failed")
        self._give_data(ce)
        store.prune_superseded_case_data(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track=self.track)
        self.assertIsNone(self._data(ce))

    def test_another_players_data_is_untouched(self):
        mine = self._submit(self.alice, code="a\n")
        theirs = self._submit(self.bob, code="b\n")
        self._give_data(mine)
        self._give_data(theirs)
        store.prune_superseded_case_data(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track=self.track)
        self.assertIsNotNone(self._data(theirs))

    def test_another_track_is_untouched(self):
        """`track` is part of the player's identity here: submitting on one
        track must not prune a program on another."""
        self.cur.execute(
            "UPDATE problems SET tracks=?"
            " WHERE id=?",
            ('[{"id":"main","name":"正式"},{"id":"ai","name":"AI"}]',
             self.problem_id))
        on_main = self._submit(self.alice, code="a\n", track="main")
        on_ai = self._submit(self.alice, code="b\n", track="ai")
        self._give_data(on_main, value={"main": True})
        self._give_data(on_ai, value={"ai": True})

        store.prune_superseded_case_data(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track="main")
        self.assertEqual(self._data(on_ai), {"ai": True})

    def test_case_results_and_scores_survive(self):
        """X9: the history is kept. Only the data table is pruned."""
        first = self._submit(self.alice, code="a\n")
        self._give_data(first)
        store.set_status(self.cur, first, status="done")
        self._submit(self.alice, code="b\n")
        store.prune_superseded_case_data(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track=self.track)
        self.assertEqual(
            store.case_results(self.cur, first, phase="contest"),
            [{"index": 0, "verdict": "ok", "score": 1}])
        self.assertIsNotNone(store.submission(self.cur, first))

    def test_submitting_through_the_api_prunes(self):
        """The wiring: `api.submit` calls the prune in its own transaction."""
        first = self._submit(self.alice, code="a\n")
        store.set_status(self.cur, first, status="done")
        self._give_data(first)

        api.submit(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track=self.track, code="print('new')\n", language="python",
            now=NOW, max_bytes=256 * 1024)
        self.assertIsNone(self._data(first))
