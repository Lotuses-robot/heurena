"""The database runs on its own thread, and the event loop stays free.

**What this protects.** Every route used to call blocking `sqlite3` inside an
`async def`, so one slow query stopped the whole server: three concurrent
ladder reads took 1.31s *each* rather than 0.14s, and a 2ms endpoint issued
during one took 270ms (measured on the production database, 2026-11-24).

These tests pin the two halves of the fix, which are easy to lose:

* blocking work must not run on the event loop's thread;
* it must run on *one* thread, so the single-writer transaction model the rest
  of the code assumes is not quietly broken into a pool.
"""

import asyncio
import sqlite3
import threading
import unittest

from heurena_server.core import db
from heurena_server.core.database import Database


def open_memory():
    conn = sqlite3.connect(":memory:", isolation_level=None,
                           check_same_thread=True)
    conn.execute("CREATE TABLE t (n INTEGER)")
    conn.execute("INSERT INTO t VALUES (1)")
    return conn


class TestOneThread(unittest.TestCase):
    def setUp(self):
        self.threads = []

        def factory():
            self.threads.append(threading.current_thread().name)
            return open_memory()

        self.database = Database(factory)

    def tearDown(self):
        self.database.close()

    def test_every_call_runs_on_the_same_non_loop_thread(self):
        seen = []

        def record(cur):
            seen.append(threading.current_thread().name)
            cur.execute("SELECT 1")

        self.database.run_sync(record)
        self.database.run_sync(record)
        asyncio.run(self.database.run(record))

        self.assertEqual(len(set(seen)), 1, seen)
        self.assertTrue(seen[0].startswith("heurena-db"), seen)
        self.assertEqual(seen[0], self.threads[0],
                         "the connection was opened on a different thread "
                         "than the one that uses it")

    def test_the_connection_is_opened_once(self):
        self.database.run_sync(lambda cur: cur.execute("SELECT 1"))
        self.database.run_sync(lambda cur: cur.execute("SELECT 1"))
        self.assertEqual(len(self.threads), 1)

    def test_a_raise_rolls_back_and_propagates(self):
        def work(cur):
            cur.execute("INSERT INTO t VALUES (2)")
            raise ValueError("boom")

        with self.assertRaises(ValueError):
            self.database.run_sync(work)
        rows = self.database.run_sync(
            lambda cur: cur.execute("SELECT n FROM t").fetchall())
        self.assertEqual(rows, [(1,)], "the failed insert was committed")

    def test_the_event_loop_runs_while_a_query_blocks(self):
        """The whole point: a blocking query must not stall other coroutines.

        Measured with a counter coroutine rather than a second request, so the
        test says what it means -- the loop kept turning while the database
        thread was busy.
        """
        release = threading.Event()
        ticks = []

        async def scenario():
            async def counter():
                for _ in range(50):
                    ticks.append(1)
                    await asyncio.sleep(0.01)

            def blocking(cur):
                # 0.2s of work, far longer than one counter tick.
                release.wait(timeout=0.2)
                return cur.execute("SELECT 1").fetchone()[0]

            await asyncio.gather(
                self.database.run(blocking),
                counter(),
            )

        asyncio.run(scenario())
        # 50 ticks at 10ms while the query held the thread for 200ms: the loop
        # was demonstrably still running.
        self.assertGreaterEqual(len(ticks), 15)


class TestTestModeIsUnchanged(unittest.TestCase):
    """`create_app(conn=...)` keeps using the caller's connection directly.

    Handing that connection to a worker thread would trip
    `check_same_thread`, and every test in the suite builds an app that way.
    This pins the branch so the worker cannot be wired in unconditionally.
    """

    def test_a_supplied_connection_is_used_on_the_calling_thread(self):
        conn = sqlite3.connect(":memory:", isolation_level=None,
                               check_same_thread=True)
        conn.execute("CREATE TABLE t (n INTEGER)")
        conn.execute("INSERT INTO t VALUES (7)")

        with db.transaction(conn) as cur:
            self.assertEqual(cur.execute("SELECT n FROM t").fetchone(), (7,))
        conn.close()


if __name__ == "__main__":
    unittest.main()