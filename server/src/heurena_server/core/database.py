"""All database work, on one thread that owns the connection.

**Why this exists.** Every route used to call the blocking `sqlite3` API
directly inside an `async def`. That is a synchronous call on the thread
running the event loop, so while it ran, the server handled nothing else -- no
other request, no scheduler tick, no sandbox poll. Measured on the production
database, three concurrent ladder reads took 1.31s *each* where one took
0.14s, and a 2ms endpoint issued during one took 270ms. A slow query did not
just delay its own caller; it stopped the whole server.

**One thread, not a pool.** SQLite connections are cheap to open but a pool
would mean several writers to one file, and this codebase's transaction model
assumes one (`db.transaction` takes the write lock up front with
`BEGIN IMMEDIATE`, and several flows -- matching, settling, snapshotting --
read then write inside one transaction and would deadlock against themselves
in a WAL database with a second writer). Serialising all database work on a
single thread keeps exactly the semantics the rest of the code was written
against, and moves the waiting off the event loop, which is the actual fix.

The cost is that database work is now serialised *by design* rather than by
accident. That is the same throughput as before for writes, and strictly
better for everything else: the event loop can accept connections, parse
requests, and answer the two endpoints that touch no database while a query
runs.

**Why the connection is opened on this thread.** `db.connect` uses
`check_same_thread=True` -- deliberately, as a guard. So the worker owns the
connection from the moment it is created; nothing else ever touches it.
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, TypeVar

from heurena_server.core import db

log = logging.getLogger(__name__)

T = TypeVar("T")


class Database:
    """Owns one connection on one thread. Every query goes through `run`.

    Usable from the event loop (`await db.run(fn)`) and from synchronous code
    such as tests and the scheduler (`db.run_sync(fn)`). Both enqueue onto the
    same single thread, so they cannot interleave.
    """

    def __init__(self, open_connection: Callable[[], Any]) -> None:
        self._open = open_connection
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="heurena-db"
        )
        #: The connection, created on the worker thread and never touched
        #: from another. `None` until the first call -- which is also what
        #: lets a test hand in an already-built connection.
        self.conn = None

    def _ensure(self):
        if self.conn is None:
            self.conn = self._open()
        return self.conn

    def run_sync(self, work: Callable[[Any], T]) -> T:
        """Run `work(cur)` in a transaction, on the database thread.

        `work` receives a cursor and may do anything a transaction may do.
        Raising propagates to the caller unchanged; `db.transaction` has
        already rolled back.
        """
        return self._executor.submit(self._in_transaction, work).result()

    async def run(self, work: Callable[[Any], T]) -> T:
        """`run_sync`, without blocking the event loop."""
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, self._in_transaction, work
        )

    def _in_transaction(self, work):
        # The connection is opened lazily *here* so it is created on this
        # thread -- the one that will use it for the rest of the process's
        # life. `_ensure` is only ever reached from this thread.
        conn = self._ensure()
        with db.transaction(conn) as cur:
            return work(cur)

    def close(self) -> None:
        """Shut the executor down and close the connection on its own thread."""

        def close_conn():
            if self.conn is not None:
                self.conn.close()
                self.conn = None

        try:
            self._executor.submit(close_conn).result()
        finally:
            self._executor.shutdown(wait=True)