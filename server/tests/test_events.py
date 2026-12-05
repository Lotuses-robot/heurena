"""Time events: registration, firing, and the isolation between them.

The seam these tests pin is the whole point of the refactor: core knows
*when*, the problem type knows *what*. Everything below is a property that
breaks quietly if a later change gets it wrong.

Three of these are regression tests for bugs found in design review, and each
would have been a production outage:

* two events at the same moment for the same problem used to raise `TypeError`
  inside the sort, taking the whole tick with it;
* one event raising used to be able to roll back another's work, because the
  batch shared a transaction;
* a type answering a word core does not know used to be a 500, which would
  blank the whole problem list rather than one phase.
"""

import asyncio
import sqlite3
import unittest

from heurena_server.core import db, events
from heurena_server.core.db import create_schema
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA
from heurena_server import scheduler

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)

NOW = "2026-11-19T10:00:00Z"
LATER = "2026-11-20T00:00:00Z"


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys=ON")
        create_schema(self.conn, ALL_SCHEMAS)
        self.cur = self.conn.cursor()
        self.cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,"
            " fingerprint,loaded_at,tracks)"
            " VALUES ('p','P','versus','s.md','judge.py',?,?,512,'fp',?,?)",
            ("2026-11-19T00:00:00Z", LATER, NOW,
             '[{"id":"ai","name":"A"},{"id":"human","name":"H"}]'),
        )
        events.reset()

    def tearDown(self):
        events.reset()
        self.conn.close()

    def _cfg(self):
        from heurena_server import config
        return config.Config()


class Probe:
    """A problem type that records what it was asked, and answers what it is told."""

    def __init__(self, *, done_after=1, phases=None, raises=False):
        self.calls = []
        self.done_after = done_after
        self.phases = phases or {"ai": "ongoing", "human": "ongoing"}
        self.raises = raises
        self.events = []

    def on_load(self, cur, *, pack, now):
        for when in self.events:
            events.at(when=when, problem_id=pack.id,
                      callback=self.on_time)

    def on_time(self, cur, *, problem_id, now):
        self.calls.append((problem_id, now))
        if self.raises:
            raise RuntimeError("probe exploded")
        return len(self.calls) >= self.done_after

    def track_phases(self, cur, *, problem_id, now):
        return self.phases


class Pack:
    def __init__(self, kind="versus", id="p"):
        self.kind = kind
        self.id = id


# ── registration and firing ─────────────────────────────────────────────────


class TestRegistration(Base):
    def test_on_load_registers_the_events_the_type_asks_for(self):
        probe = Probe()
        probe.events = [LATER]
        events.register("versus", probe)
        events.on_loaded(self.cur, pack=Pack(), now=NOW)
        self.assertEqual(len(events.pending()), 1)
        self.assertEqual(events.pending()[0].when, LATER)

    def test_an_unregistered_kind_raises_the_documented_error(self):
        with self.assertRaises(events.TypeUnavailable):
            events.on_loaded(self.cur, pack=Pack(kind="nope"), now=NOW)

    def test_reset_empties_both_the_types_and_the_schedule(self):
        events.register("versus", Probe())
        events.at(when=LATER, problem_id="p", callback=lambda **k: True)
        events.reset()
        self.assertEqual(events.pending(), [])
        self.assertFalse(events.registered("versus"))


class TestFiring(Base):
    def test_an_event_does_not_run_before_its_time(self):
        probe = Probe()
        probe.events = [LATER]
        events.register("versus", probe)
        events.on_loaded(self.cur, pack=Pack(), now=NOW)

        scheduler.tick(self.conn, self._cfg(), now=NOW)
        self.assertEqual(probe.calls, [], "nothing is due yet")

    def test_a_callback_returning_false_stays_scheduled(self):
        probe = Probe(done_after=3)
        probe.events = [LATER]
        events.register("versus", probe)
        events.on_loaded(self.cur, pack=Pack(), now=NOW)

        for expected in (1, 2):
            scheduler.tick(self.conn, self._cfg(), now=LATER)
            self.assertEqual(len(probe.calls), expected)
            self.assertEqual(len(events.pending()), 1, "still polling")

        scheduler.tick(self.conn, self._cfg(), now=LATER)
        self.assertEqual(len(probe.calls), 3)
        self.assertEqual(events.pending(), [], "done, so dropped")

    def test_a_finished_event_never_runs_again(self):
        probe = Probe()
        probe.events = [LATER]
        events.register("versus", probe)
        events.on_loaded(self.cur, pack=Pack(), now=NOW)

        scheduler.tick(self.conn, self._cfg(), now=LATER)
        scheduler.tick(self.conn, self._cfg(), now=LATER)
        self.assertEqual(len(probe.calls), 1)


class TestOrdering(Base):
    def test_two_events_at_the_same_moment_for_the_same_problem_do_not_crash(self):
        """The design review's A1: sorting tuples that hold callables raises.

        Freezing a ladder and publishing a final board at `ends_at` is a real
        thing to want, so this is not a hypothetical tie.
        """
        first, second = [], []
        events.at(when=LATER, problem_id="p",
                  callback=lambda cur, **k: first.append(1) or True)
        events.at(when=LATER, problem_id="p",
                  callback=lambda cur, **k: second.append(1) or True)

        scheduler.tick(self.conn, self._cfg(), now=LATER)

        self.assertEqual(first, [1])
        self.assertEqual(second, [1])

    def test_events_fire_in_time_order_across_problems(self):
        seen = []
        events.at(when="2026-11-19T12:00:00Z", problem_id="b",
                  callback=lambda cur, **k: seen.append("later") or True)
        events.at(when="2026-11-19T11:00:00Z", problem_id="a",
                  callback=lambda cur, **k: seen.append("earlier") or True)

        scheduler.tick(self.conn, self._cfg(), now=LATER)

        self.assertEqual(seen, ["earlier", "later"])


# ── isolation ───────────────────────────────────────────────────────────────


class TestIsolation(Base):
    def test_one_event_raising_does_not_stop_the_other(self):
        """The design review's E1: a shared transaction would roll this back.

        Engineering's system test blowing up must not stop versus's freeze,
        and must not stop the freeze from being retried either.
        """
        healthy, broken = [], []

        def boom(cur, **kwargs):
            broken.append(1)
            raise RuntimeError("this type is having a bad day")

        events.at(when=LATER, problem_id="broken",
                  callback=boom)
        events.at(when=LATER, problem_id="p",
                  callback=lambda cur, **k: healthy.append(1) or True)

        scheduler.tick(self.conn, self._cfg(), now=LATER)

        self.assertEqual(healthy, [1], "the healthy event still ran")
        self.assertEqual(broken, [1])

    def test_a_failing_event_is_retried_on_the_next_tick(self):
        attempts = []

        def flaky(cur, **kwargs):
            attempts.append(1)
            if len(attempts) < 2:
                raise RuntimeError("transient")
            return True

        events.at(when=LATER, problem_id="p", callback=flaky)

        scheduler.tick(self.conn, self._cfg(), now=LATER)
        self.assertEqual(len(events.pending()), 1, "kept for the next attempt")

        scheduler.tick(self.conn, self._cfg(), now=LATER)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(events.pending(), [])

    def test_the_failing_event_rolled_back_only_its_own_work(self):
        """A half-written row from the broken event must not survive.

        This is the property a savepoint would also give; it is tested
        because the *transaction split* is what actually implements it.
        """
        def writes_then_raises(cur, **kwargs):
            cur.execute(
                "UPDATE problems SET title='half-written' WHERE id='p'")
            raise RuntimeError("after the write")

        events.at(when=LATER, problem_id="p", callback=writes_then_raises)
        scheduler.tick(self.conn, self._cfg(), now=LATER)

        title = self.cur.execute(
            "SELECT title FROM problems WHERE id='p'").fetchone()[0]
        self.assertEqual(title, "P", "the failed event's write was rolled back")


# ── the production loop ─────────────────────────────────────────────────────


class TestRunForever(unittest.IsolatedAsyncioTestCase):
    """`run_forever` is the loop production actually runs.

    Regression for b25f7fb: `_fire_events` was wired into `tick` only, and
    production calls `run_forever`, not `tick`. Every end-time event therefore
    never fired -- ohjing's system test sat unstarted four and a half hours
    past its `endsAt`, `engineering_problem_state` empty, the API still saying
    `ongoing`.

    No clock injection is needed: the event is due in 2000, and the only
    thing the test waits on is the loop cadence.
    """

    async def asyncSetUp(self):
        from heurena_server.core.database import Database

        def open_conn():
            conn = sqlite3.connect(":memory:", isolation_level=None)
            conn.execute("PRAGMA foreign_keys=ON")
            create_schema(conn, ALL_SCHEMAS)
            return conn

        events.reset()
        self.database = Database(open_conn)
        self._task = None

    async def asyncTearDown(self):
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self.database.close()
        events.reset()

    def _start(self):
        from dataclasses import replace

        from heurena_server import config

        self._task = asyncio.create_task(
            scheduler.run_forever(
                self.database, replace(config.Config(), tick_seconds=0.01)))

    async def _until(self, predicate):
        for _ in range(200):
            if predicate():
                return
            await asyncio.sleep(0.01)
        self.fail("the scheduler did not reach the expected state in 2s")

    async def test_a_due_event_fires_and_is_dropped(self):
        fired = []
        events.at(when="2000-01-01T00:00:00Z", problem_id="p",
                  callback=lambda cur, **k: fired.append(1) or True)

        self._start()

        await self._until(lambda: not events.pending())
        self.assertEqual(fired, [1])

    async def test_an_event_asking_for_another_tick_stays_scheduled(self):
        calls = []

        def poll(cur, **kwargs):
            calls.append(1)
            return False

        events.at(when="2000-01-01T00:00:00Z", problem_id="p", callback=poll)

        self._start()

        await self._until(lambda: len(calls) >= 3)
        self.assertEqual(len(events.pending()), 1,
                         "a callback returning False is polling, not done")


# ── phases ──────────────────────────────────────────────────────────────────


class TestPhases(Base):
    def test_phases_are_upcoming_before_the_start_time(self):
        events.register("versus", Probe())
        got = events.track_phases(
            self.cur, problem_id="p", now="2026-11-18T00:00:00Z")
        self.assertEqual(got, {"ai": "upcoming", "human": "upcoming"})

    def test_the_type_answers_after_the_start_time(self):
        events.register("versus", Probe(phases={"ai": "ongoing", "human": "ending"}))
        got = events.track_phases(self.cur, problem_id="p", now=NOW)
        self.assertEqual(got, {"ai": "ongoing", "human": "ending"})

    def test_an_unknown_word_is_logged_and_degraded_not_raised(self):
        """The design review's C3: a 500 here blanks every problem's status.

        `list_problems` asks this for every problem, so one type's typo must
        cost one phase, not the whole list.
        """
        events.register("versus", Probe(phases={"ai": "nonsense", "human": "ended"}))
        with self.assertLogs("heurena_server.core.events", level="ERROR"):
            got = events.track_phases(self.cur, problem_id="p", now=NOW)
        self.assertEqual(got, {"ai": "ongoing", "human": "ended"})

    def test_a_missing_track_reads_ongoing_and_is_logged(self):
        events.register("versus", Probe(phases={"ai": "ended"}))
        with self.assertLogs("heurena_server.core.events", level="ERROR"):
            got = events.track_phases(self.cur, problem_id="p", now=NOW)
        self.assertEqual(got, {"ai": "ended", "human": "ongoing"})

    def test_a_type_that_raises_degrades_to_ongoing(self):
        events.register("versus", _RaisingType())
        with self.assertLogs("heurena_server.core.events", level="ERROR"):
            got = events.track_phases(self.cur, problem_id="p", now=NOW)
        self.assertEqual(got, {"ai": "ongoing", "human": "ongoing"})

    def test_no_registered_type_degrades_instead_of_raising(self):
        with self.assertLogs("heurena_server.core.events", level="ERROR"):
            got = events.track_phases(self.cur, problem_id="p", now=NOW)
        self.assertEqual(got, {"ai": "ongoing", "human": "ongoing"})

    def test_an_unknown_problem_answers_empty(self):
        self.assertEqual(
            events.track_phases(self.cur, problem_id="nope", now=NOW), {})


class _RaisingType:
    def on_load(self, cur, *, pack, now):
        pass

    def track_phases(self, cur, *, problem_id, now):
        raise KeyError("no rating row")


class TestSummarise(unittest.TestCase):
    def test_all_tracks_ended_is_ended(self):
        self.assertEqual(
            events.summarise(["ended", "ended"], NOW, LATER), "ended")

    def test_before_the_start_time_is_upcoming(self):
        self.assertEqual(
            events.summarise(["ongoing"], LATER, NOW), "upcoming")

    def test_one_track_ending_makes_the_problem_ending(self):
        self.assertEqual(
            events.summarise(["ended", "ending"], NOW, LATER), "ending")

    def test_otherwise_ongoing(self):
        self.assertEqual(
            events.summarise(["ongoing", "ended"], NOW, LATER), "ongoing")

    def test_no_tracks_is_not_ended(self):
        # A problem that declares nothing is a broken row, not a finished one.
        self.assertEqual(events.summarise([], NOW, LATER), "ongoing")


if __name__ == "__main__":
    unittest.main()
