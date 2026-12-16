"""records: the evaluation primitive.

Everything here answers one question: which sandbox is running which
evaluation, and is the answer it sent back still the current one?

Nothing here knows what an evaluation *means*. A record carries `files`,
`players` and a `seed` that the problem type put there; this module stores them
and hands them back unchanged. The judge's answer is not stored here either --
it belongs to the problem type, which writes it in its own table.

The tests use a real SQLite database. The behaviours that matter -- a claim two
callers race for, a finish that arrives twice, a deadline that has passed --
are properties of the SQL, not of this Python. Mocking them would only test
that the mock agrees with us.
"""

import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import record as rec
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA

NOW = "2026-11-19T10:00:00Z"


def iso(seconds_from_now: int) -> str:
    """A timestamp offset from NOW, in the same format the server uses."""
    base = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds_from_now)).strftime("%Y-%m-%dT%H:%M:%SZ")


class DbCase(unittest.TestCase):
    """A fresh in-memory database per test, schemas applied in dependency order.

    core before dispatch: records.problem_id references problems(id).
    """

    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(CORE_SCHEMA)
        self.conn.executescript(DISPATCH_SCHEMA)
        self.conn.execute(
            "INSERT INTO problems (id, title, kind, statement_path, judge_path,"
            " starts_at, ends_at, total_memory_mb,"
            " fingerprint, loaded_at)"
            " VALUES ('gomoku','G','versus','s.md','judge.py',"
            " '2026-01-01T00:00:00Z','2027-01-01T00:00:00Z', 512, 'fp', ?)",
            (NOW,),
        )
        self.cur = self.conn.cursor()

    def make(self, **overrides):
        fields = dict(
            problem_id="gomoku",
            seed="seed-1",
            files={"player_a.py": "A", "player_b.py": "B"},
            players=2,
        )
        fields.update(overrides)
        return rec.create(self.cur, now=NOW, **fields)

    def claim(self, token="A", now=NOW, deadline=iso(90)):
        return rec.claim(self.cur, token=token, now=now, deadline=deadline)


class TestCreate(DbCase):
    def test_roundtrip(self):
        record_id = self.make()
        row = rec.get(self.cur, record_id)
        self.assertEqual(row.problem_id, "gomoku")
        self.assertEqual(row.seed, "seed-1")
        self.assertEqual(row.players, 2)
        self.assertEqual(
            row.files, {"player_a.py": "A", "player_b.py": "B"}
        )
        self.assertEqual(row.state, "created")
        self.assertIsNone(row.key)

    def test_files_are_stored_verbatim(self):
        # Code with characters a hand-rolled encoding would mangle: quotes,
        # newlines, tabs, non-ASCII.
        code = 'print("你好")\n\tx = \'\\\'\n'
        record_id = self.make(files={"player_a.py": code, "player_b.py": code})
        stored = rec.get(self.cur, record_id).files
        self.assertEqual(stored["player_a.py"], code)


class TestClaim(DbCase):
    def test_sets_dispatch_fields(self):
        record_id = self.make()
        claimed = self.claim()
        self.assertEqual(claimed.id, record_id)
        self.assertEqual(claimed.state, "dispatched")
        self.assertEqual(claimed.sandbox_token_hash, rec.token_hash("A"))
        self.assertEqual(claimed.dispatches, 1)
        self.assertIsNotNone(claimed.key)
        self.assertEqual(claimed.dispatched_at, NOW)
        self.assertEqual(claimed.deadline_at, iso(90))

    def test_the_stored_token_is_a_hash_not_plaintext(self):
        record_id = self.make()
        self.claim(token="A" * 64)
        stored = self.conn.execute(
            "SELECT sandbox_token_hash FROM records WHERE id=?", (record_id,)
        ).fetchone()[0]
        self.assertEqual(stored, rec.token_hash("A" * 64))
        self.assertEqual(len(stored), 64)
        self.assertNotIn("A" * 64, stored)

    def test_each_claim_gets_a_new_key(self):
        self.make(seed="s1")
        self.make(seed="s2")
        a, b = self.claim(), self.claim(token="A")
        self.assertNotEqual(a.key, b.key)

    def test_second_claim_does_not_take_the_same_record(self):
        self.make()
        self.assertIsNotNone(self.claim(token="A"))
        self.assertIsNone(
            self.claim(token="B"), "the only record was already taken"
        )

    def test_oldest_created_wins(self):
        early = self.make()
        later = self.make()
        self.cur.execute("UPDATE records SET created_at=? WHERE id=?", (iso(60), later))
        self.assertEqual(self.claim().id, early)

    def test_a_sandbox_that_refused_cannot_claim_it_again(self):
        record_id = self.make()
        self.conn.execute(
            "INSERT INTO refusals (sandbox_token_hash, record_id, refused_at) VALUES (?,?,?)",
            (rec.token_hash("A"), record_id, iso(0)),
        )
        self.assertIsNone(
            self.claim(token="A"), "A refused it moments ago and must be passed over"
        )

    def test_the_refusal_cools_down(self):
        record_id = self.make()
        self.conn.execute(
            "INSERT INTO refusals (sandbox_token_hash, record_id, refused_at) VALUES (?,?,?)",
            (rec.token_hash("A"), record_id, iso(-60)),
        )
        self.assertEqual(self.claim(token="A").id, record_id)

    def test_another_sandbox_can_still_claim_it(self):
        record_id = self.make()
        self.conn.execute(
            "INSERT INTO refusals (sandbox_token_hash, record_id, refused_at) VALUES (?,?,?)",
            (rec.token_hash("A"), record_id, iso(0)),
        )
        self.assertEqual(self.claim(token="B").id, record_id)


class TestFinish(DbCase):
    def setUp(self):
        super().setUp()
        self.record_id = self.make()
        self.claimed = self.claim()

    def test_ok_on_the_current_key(self):
        result = rec.finish(self.cur, key=self.claimed.key, now=NOW)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.record.id, self.record_id)
        self.assertEqual(rec.get(self.cur, self.record_id).state, "finished")

    def test_a_second_finish_is_a_duplicate(self):
        rec.finish(self.cur, key=self.claimed.key, now=NOW)
        self.assertEqual(
            rec.finish(self.cur, key=self.claimed.key, now=NOW).status, "duplicate"
        )

    def test_an_unknown_key_is_expired(self):
        self.assertEqual(rec.finish(self.cur, key="nope", now=NOW).status, "expired")

    def test_a_key_from_a_previous_dispatch_is_expired(self):
        old_key = self.claimed.key
        rec.reclaim_expired(self.cur, now=iso(120))
        self.claim(token="B", now=iso(120), deadline=iso(210))
        self.assertEqual(
            rec.finish(self.cur, key=old_key, now=iso(120)).status, "expired"
        )

    def test_finish_does_not_touch_other_records(self):
        other = self.make(seed="other")
        rec.finish(self.cur, key=self.claimed.key, now=NOW)
        self.assertEqual(rec.get(self.cur, other).state, "created")


class TestReclaim(DbCase):
    def test_only_expired_dispatches_are_reclaimed(self):
        stale = self.make(seed="stale")
        live = self.make(seed="live")
        self.claim(token="A", deadline=iso(10))
        self.claim(token="B", deadline=iso(600))

        self.assertEqual(rec.reclaim_expired(self.cur, now=iso(60)), 1)

        self.assertEqual(rec.get(self.cur, stale).state, "created")
        self.assertEqual(rec.get(self.cur, live).state, "dispatched")

    def test_reclaim_clears_the_key_but_keeps_the_attempt_count(self):
        record_id = self.make()
        self.claim(deadline=iso(10))
        rec.reclaim_expired(self.cur, now=iso(60))
        row = rec.get(self.cur, record_id)
        self.assertIsNone(row.key)
        self.assertEqual(row.dispatches, 1, "the attempt still happened")

    def test_reclaimed_record_can_be_dispatched_again(self):
        record_id = self.make()
        self.claim(deadline=iso(10))
        rec.reclaim_expired(self.cur, now=iso(60))
        again = self.claim(token="B", now=iso(60), deadline=iso(150))
        self.assertEqual(again.id, record_id)
        self.assertEqual(again.dispatches, 2)


class TestReanchor(DbCase):
    """Moving a live dispatch's start and expiry to the ready moment."""

    def test_the_start_and_the_window_move_together(self):
        record_id = self.make()
        claimed = self.claim(deadline=iso(9000))
        rec.reanchor(self.cur, key=claimed.key, now=iso(600), deadline=iso(755))
        row = rec.get(self.cur, record_id)
        self.assertEqual(row.dispatched_at, iso(600))
        self.assertEqual(row.deadline_at, iso(755))

    def test_the_prefetch_allowance_is_not_carried_over(self):
        record_id = self.make()
        claimed = self.claim(deadline=iso(9000))
        rec.reanchor(self.cur, key=claimed.key, now=iso(600), deadline=iso(755))
        row = rec.get(self.cur, record_id)
        self.assertEqual(
            (datetime.strptime(row.deadline_at, "%Y-%m-%dT%H:%M:%SZ")
             - datetime.strptime(row.dispatched_at, "%Y-%m-%dT%H:%M:%SZ")
             ).total_seconds(), 155)

    def test_the_state_and_the_key_are_untouched(self):
        record_id = self.make()
        claimed = self.claim(deadline=iso(9000))
        rec.reanchor(self.cur, key=claimed.key, now=iso(600), deadline=iso(755))
        row = rec.get(self.cur, record_id)
        self.assertEqual(row.state, "dispatched")
        self.assertEqual(row.key, claimed.key)
        self.assertEqual(row.dispatches, 1)

    def test_a_second_ready_moves_it_again(self):
        record_id = self.make()
        claimed = self.claim(deadline=iso(9000))
        rec.reanchor(self.cur, key=claimed.key, now=iso(600), deadline=iso(755))
        rec.reanchor(self.cur, key=claimed.key, now=iso(700), deadline=iso(855))
        row = rec.get(self.cur, record_id)
        self.assertEqual(row.dispatched_at, iso(700))
        self.assertEqual(row.deadline_at, iso(855))

    def test_a_reclaimed_key_is_not_reanchored(self):
        record_id = self.make()
        claimed = self.claim(deadline=iso(10))
        rec.reclaim_expired(self.cur, now=iso(60))
        rec.reanchor(self.cur, key=claimed.key, now=iso(70), deadline=iso(200))
        row = rec.get(self.cur, record_id)
        self.assertEqual(row.state, "created")
        self.assertIsNone(row.key)
        self.assertEqual(row.deadline_at, iso(10))

    def test_a_settled_key_is_not_reanchored(self):
        record_id = self.make()
        claimed = self.claim(deadline=iso(9000))
        rec.finish(self.cur, key=claimed.key, now=iso(30))
        rec.reanchor(self.cur, key=claimed.key, now=iso(70), deadline=iso(200))
        row = rec.get(self.cur, record_id)
        self.assertEqual(row.state, "finished")
        self.assertEqual(row.dispatched_at, NOW)

    def test_an_unknown_key_touches_nothing(self):
        record_id = self.make()
        self.claim(deadline=iso(9000))
        rec.reanchor(self.cur, key="not-a-key", now=iso(70), deadline=iso(200))
        row = rec.get(self.cur, record_id)
        self.assertEqual(row.dispatched_at, NOW)
        self.assertEqual(row.deadline_at, iso(9000))

    def test_a_reanchored_dispatch_survives_the_old_deadline(self):
        """The reclaim scan reads one window; a fetch that outlived the claim's
        window must not be taken away from the driver that is still working."""
        record_id = self.make()
        claimed = self.claim(deadline=iso(10))
        rec.reanchor(self.cur, key=claimed.key, now=iso(5), deadline=iso(9000))
        self.assertEqual(rec.reclaim_expired(self.cur, now=iso(60)), 0)
        self.assertEqual(rec.get(self.cur, record_id).state, "dispatched")

    def test_a_prefetch_that_overruns_its_window_is_reclaimed_and_redispatched(self):
        record_id = self.make()
        self.claim(token="A", deadline=iso(9000))
        self.assertEqual(rec.reclaim_expired(self.cur, now=iso(9001)), 1)
        again = self.claim(token="B", now=iso(9001), deadline=iso(18000))
        self.assertEqual(again.id, record_id)
        self.assertEqual(again.dispatches, 2)


class TestInvalidateAllOnRestart(DbCase):
    def test_every_dispatched_record_goes_back_to_created(self):
        self.make(seed="a")
        self.make(seed="b")
        self.claim(token="A", deadline=iso(600))
        self.claim(token="B", deadline=iso(600))

        self.assertEqual(rec.invalidate_all_on_restart(self.cur), 2)

        rows = self.cur.execute("SELECT state, key FROM records ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in rows], ["created", "created"])
        self.assertEqual([r[1] for r in rows], [None, None])

    def test_finished_records_are_untouched(self):
        record_id = self.make()
        claimed = self.claim()
        rec.finish(self.cur, key=claimed.key, now=NOW)

        self.assertEqual(rec.invalidate_all_on_restart(self.cur), 0)
        self.assertEqual(rec.get(self.cur, record_id).state, "finished")


if __name__ == "__main__":
    unittest.main()