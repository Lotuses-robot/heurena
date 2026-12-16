"""Crediting the pack's words, and reading them back.

The rules pinned here are the ones the interface promises and the arithmetic
depends on:

* one case credits each word it carried, once -- a re-dispatched case does not
  count twice, because the credit sits behind the same first-write guard as the
  score;
* `contest` and `system` are counted apart, and read apart;
* a bad `tags` costs the tags, not the score (`docs/api.md` §6): `score`/`reason`
  are what a case is scored on;
* a compile-failed probe credits nothing -- the program never ran;
* a declared `statsTags` vocabulary is zero-filled, an undeclared word is still
  reported;
* the counts are public, and they are on the detail endpoint only.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from engineering_base import EngineeringCase, NOW
from heurena_server.engineering import api, judge, settle, store


def scored(points, *tags):
    return {"score": points, "reason": "ok", "tags": list(tags)}


class TagsCase(EngineeringCase):
    def start(self, **overrides):
        sid = self.new_submission(**overrides)
        judge.start_contest(self.cur, submission=store.submission(self.cur, sid),
                            pack=self.pack(), now=NOW)
        return sid

    def probe(self, sid):
        return self.records_of(sid)[0][0]

    def next_record(self, sid, index):
        """The record for one contest index, topping the pipeline up if needed."""
        for rid, case_index in self.records_of(sid):
            if case_index == index:
                return rid
        judge.top_up(self.cur, submission=store.submission(self.cur, sid),
                     pack=self.pack(), now=NOW)
        for rid, case_index in self.records_of(sid):
            if case_index == index:
                return rid
        raise AssertionError(f"case {index} was never created")

    def tags(self, sid, phase=store.PHASE_CONTEST):
        return store.read_tags(self.cur, sid, phase=phase)


class TestCrediting(TagsCase):
    def test_one_case_credits_each_word_once(self):
        sid = self.start()
        self.settle_record(self.probe(sid), scored(10, "correct", "all_placed"))
        self.assertEqual(self.tags(sid), {"correct": 1, "all_placed": 1})

    def test_the_same_word_from_two_cases_counts_twice(self):
        sid = self.start()
        self.settle_record(self.next_record(sid, 0), scored(10, "correct"))
        self.settle_record(self.next_record(sid, 1), scored(20, "correct"))
        self.assertEqual(self.tags(sid), {"correct": 2})
        self.assertEqual(store.submission(self.cur, sid)["score"], 30)

    def test_a_word_repeated_inside_one_case_counts_twice(self):
        """The list is what the judge said; the store does not deduplicate it."""
        sid = self.start()
        self.settle_record(self.probe(sid), scored(1, "x", "x"))
        self.assertEqual(self.tags(sid), {"x": 2})

    def test_a_repeated_case_does_not_credit_twice(self):
        """A record reclaimed and re-dispatched settles once (X27)."""
        sid = self.start()
        rid = self.probe(sid)
        self.settle_record(rid, scored(7, "correct"))
        settle.apply(self.cur, record_id=rid,
                     outcome=scored(7, "correct"), now=NOW)
        self.assertEqual(self.tags(sid), {"correct": 1})
        self.assertEqual(store.submission(self.cur, sid)["score"], 7)

    def test_no_tags_means_no_rows(self):
        sid = self.start()
        self.settle_record(self.probe(sid), {"score": 5, "reason": "ok"})
        self.assertEqual(self.tags(sid), {})

    def test_an_empty_list_means_no_rows(self):
        sid = self.start()
        self.settle_record(self.probe(sid), scored(5))
        self.assertEqual(self.tags(sid), {})


class TestBadTags(TagsCase):
    """A malformed annotation is dropped; the case is scored anyway."""

    def _settle(self, tags):
        sid = self.start()
        self.settle_record(
            self.probe(sid), {"score": 42, "reason": "ok", "tags": tags})
        return sid

    def test_a_string_instead_of_a_list_is_dropped(self):
        sid = self._settle("correct")
        self.assertEqual(self.tags(sid), {})
        self.assertEqual(store.submission(self.cur, sid)["score"], 42)
        self.assertEqual(store.submission(self.cur, sid)["cases_failed"], 0)

    def test_a_dict_instead_of_a_list_is_dropped(self):
        sid = self._settle({"correct": 1})
        self.assertEqual(self.tags(sid), {})
        self.assertEqual(store.submission(self.cur, sid)["score"], 42)

    def test_a_non_string_element_drops_the_whole_list(self):
        sid = self._settle(["correct", 7])
        self.assertEqual(self.tags(sid), {})
        self.assertEqual(store.submission(self.cur, sid)["score"], 42)
        self.assertEqual(store.case_results(
            self.cur, sid, phase="contest")[0]["verdict"], "ok")

    def test_an_empty_string_element_drops_the_whole_list(self):
        sid = self._settle(["correct", ""])
        self.assertEqual(self.tags(sid), {})
        self.assertEqual(store.submission(self.cur, sid)["score"], 42)

    def test_a_null_tags_is_dropped(self):
        sid = self._settle(None)
        self.assertEqual(self.tags(sid), {})
        self.assertEqual(store.submission(self.cur, sid)["score"], 42)


class TestWhichCasesCount(TagsCase):
    def test_a_failed_case_keeps_its_words(self):
        """An invalid score is `failed`, but the judge still described the case."""
        sid = self.start()
        self.settle_record(self.probe(sid),
                           {"score": -1, "reason": "x", "tags": ["crash"]})
        self.assertEqual(self.tags(sid), {"crash": 1})
        row = store.submission(self.cur, sid)
        self.assertEqual(row["cases_failed"], 1)
        self.assertEqual(row["score"], 0)

    def test_a_ce_probe_credits_nothing(self):
        """X25: the program never ran, so the probe's words are the compiler's."""
        sid = self.start()
        self.settle_record(self.probe(sid), {
            "score": 0, "reason": "compile_failed",
            "tags": ["compile_failed"],
            "compileFailed": {"main": "syntax error"},
        })
        self.assertEqual(store.submission(self.cur, sid)["status"],
                         "compile_failed")
        self.assertEqual(self.tags(sid), {})

    def test_a_failure_with_no_outcome_credits_nothing(self):
        """`ok:false` reaches `record_failure`, which records evaluation_failed."""
        sid = self.start()
        rid = self.probe(sid)
        settle.record_failure(self.cur, record_id=rid)
        self.assertEqual(self.tags(sid), {})
        self.assertEqual(store.case_results(
            self.cur, sid, phase="contest")[0]["verdict"], "evaluation_failed")


class TestPhases(TagsCase):
    def test_the_two_phases_are_counted_apart(self):
        sid = self.start()
        self.settle_record(self.probe(sid), scored(1, "correct"))
        rid, _index = self.system_records(sid)[0]
        self.settle_record(rid, scored(2, "correct"))
        self.assertEqual(self.tags(sid, store.PHASE_CONTEST), {"correct": 1})
        self.assertEqual(self.tags(sid, store.PHASE_SYSTEM), {"correct": 1})

    def test_the_sum_over_phases_is_available_to_a_caller(self):
        sid = self.start()
        self.settle_record(self.probe(sid), scored(1, "correct"))
        rid, _index = self.system_records(sid)[0]
        self.settle_record(rid, scored(2, "correct"))
        self.assertEqual(store.read_tags(self.cur, sid), {"correct": 2})

    def test_the_system_block_is_empty_before_the_rerun(self):
        sid = self.start()
        self.settle_record(self.probe(sid), scored(1, "correct"))
        self.assertEqual(self.tags(sid, store.PHASE_SYSTEM), {})


class TestZeroFill(TagsCase):
    def test_declared_words_appear_at_zero(self):
        sid = self.start()
        self.declare_stats_tags("correct", "wrong", "violation")
        self.settle_record(self.probe(sid), scored(1, "correct"))
        self.assertEqual(
            store.read_tags(self.cur, sid, phase=store.PHASE_CONTEST,
                            vocabulary=self.pack().stats_tags),
            {"correct": 1, "wrong": 0, "violation": 0})

    def test_an_undeclared_word_is_still_reported(self):
        sid = self.start()
        self.declare_stats_tags("correct")
        self.settle_record(self.probe(sid), scored(1, "surprise"))
        self.assertEqual(
            store.read_tags(self.cur, sid, phase=store.PHASE_CONTEST,
                            vocabulary=self.pack().stats_tags),
            {"correct": 0, "surprise": 1})


class TestThePayload(TagsCase):
    def test_both_blocks_are_in_the_detail(self):
        sid = self.start()
        self.settle_record(self.probe(sid), scored(1, "correct"))
        payload = api.get_submission(
            self.cur, viewer_id=self.alice, problem_id=self.problem_id,
            track=self.track, sid=sid)
        self.assertEqual(payload["tags"],
                         {"contest": {"correct": 1}, "system": {}})

    def test_a_non_author_gets_the_same_counts(self):
        sid = self.start()
        self.settle_record(self.probe(sid), scored(1, "correct"))
        for viewer in (self.bob, None):
            payload = api.get_submission(
                self.cur, viewer_id=viewer, problem_id=self.problem_id,
                track=self.track, sid=sid)
            self.assertEqual(payload["tags"]["contest"], {"correct": 1})
            self.assertNotIn("cases", payload)
            self.assertNotIn("code", payload)

    def test_the_declared_vocabulary_fills_both_blocks(self):
        sid = self.start()
        self.declare_stats_tags("correct", "wrong")
        self.settle_record(self.probe(sid), scored(1, "correct"))
        payload = api.get_submission(
            self.cur, viewer_id=None, problem_id=self.problem_id,
            track=self.track, sid=sid)
        self.assertEqual(payload["tags"], {
            "contest": {"correct": 1, "wrong": 0},
            "system": {"correct": 0, "wrong": 0},
        })

    def test_the_polled_payloads_carry_no_tags(self):
        """`mysubmission`, the history and the PUT echo are polled while a
        submission runs; a tag read per row would be paid on every poll."""
        sid = self.start()
        self.settle_record(self.probe(sid), scored(1, "correct"))
        mine = api.get_my_submission(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track=self.track)
        history = api.list_submissions(
            self.cur, user_id=self.alice, problem_id=self.problem_id,
            track=self.track)
        self.assertNotIn("tags", mine)
        self.assertNotIn("tags", history["items"][0])


class TestTableOwnership(TagsCase):
    def test_the_words_land_in_engineerings_own_table(self):
        sid = self.start()
        self.settle_record(self.probe(sid), scored(1, "correct"))
        self.assertEqual(
            self.cur.execute(
                "SELECT COUNT(*) FROM engineering_submission_stats").fetchone()[0],
            1)
        self.assertEqual(
            self.cur.execute(
                "SELECT COUNT(*) FROM submission_stats").fetchone()[0], 0,
            "versus's table is not engineering's")

    def test_deleting_the_submission_deletes_its_words(self):
        sid = self.start()
        self.settle_record(self.probe(sid), scored(1, "correct"))
        self.cur.execute("DELETE FROM engineering_submissions WHERE id=?", (sid,))
        self.assertEqual(
            self.cur.execute(
                "SELECT COUNT(*) FROM engineering_submission_stats").fetchone()[0],
            0)

    def test_an_unknown_phase_is_refused_by_the_table(self):
        import sqlite3
        sid = self.start()
        with self.assertRaises(sqlite3.IntegrityError):
            store.credit_tags(self.cur, sid, phase="warmup", tags=["x"])

    def test_the_key_serves_every_read_there_is(self):
        """No tag index: both reads are scoped by submission, so the primary
        key is the index. A tag index would only help a query with neither a
        submission nor a problem in scope, and there is no such question."""
        for sql, params in (
            ("SELECT tag, count FROM engineering_submission_stats"
             " WHERE submission_id=? AND phase=?", (1, "contest")),
            ("SELECT tag, SUM(count) FROM engineering_submission_stats"
             " WHERE submission_id=? GROUP BY tag", (1,)),
        ):
            plan = " ".join(
                row[3] for row in self.cur.execute(
                    "EXPLAIN QUERY PLAN " + sql, params))
            self.assertIn("sqlite_autoindex_engineering_submission_stats", plan)
        names = {row[0] for row in self.cur.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
            " AND tbl_name='engineering_submission_stats'")}
        self.assertEqual(names, {"sqlite_autoindex_engineering_submission_stats_1"})


if __name__ == "__main__":
    import unittest
    unittest.main()