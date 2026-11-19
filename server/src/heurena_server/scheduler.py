"""The one coroutine that advances time.

Every second, inside a single transaction:

    1. dispatch.record.reclaim_expired   -- evaluations whose deadline passed
    2. versus.advance                    -- promote, start games, freeze ladders
    3. core.accounts.cleanup_sessions    -- expired logins

The order matters only for the first two: reclaiming before advancing is what
lets a match whose game died get a replacement in the same tick.

`tick` is synchronous all the way down. That is what makes it an atomic
observe-decide-act unit without wrapping the whole thing in a transaction that
spans network I/O -- there is none.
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
    with db.transaction(conn) as cur:
        records.reclaim_expired(cur, now=moment)
        advance.run(cur, now=moment, gate=cfg.max_concurrent_matches)
        accounts.cleanup_sessions(cur, now=moment)


async def run_forever(conn, cfg) -> None:
    while True:
        try:
            tick(conn, cfg)
        except Exception:
            # One bad tick must not kill the scheduler; the next one retries.
            log.exception("scheduler tick failed")
        await asyncio.sleep(cfg.tick_seconds)
