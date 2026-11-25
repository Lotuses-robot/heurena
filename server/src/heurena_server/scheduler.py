"""The clock: three independent scans, one transaction each.

This is no longer where progress happens. A result arriving, a submission, a
match request, a cancellation -- all of those advance the state immediately,
in the transaction that handled the event (see `versus.advance.on_result` and
`push_queue`). What is left for the clock is the work that has no event to
hang on: things that become true because time passed.

    1. dispatch: an evaluation's deadline passed -> back to the pool
    2. versus:   a problem's end time passed   -> freeze the ladder
    3. core:     a session's expiry passed     -> delete it

**Three transactions, not one.** They used to share one, which meant a
`KeyError` in versus rolled back the reclaim of expired evaluations -- and
would again on the next tick, forever. `_rating` raises when a rating row is
missing, and an organiser deleting a row directly is a documented operation
(L12/L31), so that failure is reachable without any bug in this code. One
component's problem must not disable another component's recovery.

The order still matters for the first two: reclaiming before advancing is
what lets a match whose game died get a replacement in the same tick.
"""

from __future__ import annotations

import asyncio
import logging

from heurena_server.core import accounts, clock, db
from heurena_server.dispatch import record as records
from heurena_server.versus import advance

log = logging.getLogger(__name__)


def tick(conn, cfg, *, now: str | None = None) -> None:
    moment = now or clock.now()
    _step(conn, "reclaim", lambda cur: records.reclaim_expired(
        cur, now=moment))
    _step(conn, "advance", lambda cur: advance.run(
        cur, now=moment, gate=cfg.max_running_per_problem))
    _step(conn, "sessions", lambda cur: accounts.cleanup_sessions(
        cur, now=moment))


def _step(conn, name: str, work):
    """Run one step in its own transaction, isolating its failure.

    Returns the step's result, or None if it raised. The next step runs
    either way: that is the whole point of the split.
    """
    try:
        with db.transaction(conn) as cur:
            return work(cur)
    except Exception:
        log.exception("scheduler step %r failed; continuing", name)
        return None


async def run_forever(database, cfg, limiter=None) -> None:
    """Tick forever, on the database thread.

    `database` is a `core.database.Database`, not a connection: the tick does
    blocking SQLite work and must not run it on the event loop (L66).

    **Three transactions, still.** Each step is awaited separately, so each
    gets its own transaction on the worker thread -- the isolation the module
    docstring describes is not lost by moving threads. Combining them into one
    `database.run` would have made a `KeyError` in versus roll back the reclaim
    of expired evaluations, which is the exact bug the split exists to prevent.
    """
    while True:
        try:
            moment = clock.now()
            await _step_async(database, "reclaim", lambda cur: (
                records.reclaim_expired(cur, now=moment)))
            await _step_async(database, "advance", lambda cur: (
                advance.run(cur, now=moment,
                            gate=cfg.max_running_per_problem)))
            await _step_async(database, "sessions", lambda cur: (
                accounts.cleanup_sessions(cur, now=moment)))
            # Not on the database thread: the limiter is a dict behind a
            # lock, and parking it behind a slow query would let a login
            # storm's entries outlive their window.
            if limiter is not None:
                limiter.sweep()
        except Exception:
            # Each step already guards itself; this catches the bookkeeping
            # around them, which must not kill the loop either.
            log.exception("scheduler tick failed")
        await asyncio.sleep(cfg.tick_seconds)


async def _step_async(database, name: str, work):
    """One step on the database thread, its failure isolated from the rest."""
    try:
        return await database.run(work)
    except Exception:
        log.exception("scheduler step %r failed; continuing", name)
        return None