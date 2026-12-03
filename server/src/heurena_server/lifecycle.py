"""Opening the database and getting it ready to serve.

Three things have to happen before the first request and only once:

* the schemas are applied, in the order the caller gives (core -> dispatch ->
  versus, because each refers to the previous one's tables) -- for a new
  database;
* an existing database is migrated to the latest version (migrations.py);
* in-flight evaluations from the previous process are invalidated, so a result
  that arrives for a game nobody remembers cannot settle normally.

All of it lives here rather than in `__main__` so tests and probes can get the
same prepared state without duplicating the steps.
"""

from __future__ import annotations

import logging

from heurena_server import migrations
from heurena_server.core import clock, db, events, problems
from heurena_server.dispatch import record as records

log = logging.getLogger(__name__)


def open_and_prepare(db_path: str, *, problems_dir: str, schemas,
                     register_types=None) -> "object":
    """Open a connection and leave it ready to serve. Never raises for a bad pack.

    `register_types` wires each problem type into `core.events`. It runs
    **after** `events.reset()` and **before** `load_all`, and that position is
    the whole reason it is a parameter rather than a call in `create_app`:
    reset empties the type registry, so a registration made before this
    function runs is gone by the time the loader asks which type answers for a
    pack. Measured: without this, startup logged `no problems loaded` and the
    platform came up empty -- because `events.on_loaded` raised
    `TypeUnavailable` for every pack. The composition point still decides
    *which* types exist (it passes the callback); this function only decides
    *when* they are registered.
    """
    conn = db.connect(db_path)
    db.create_schema(conn, schemas)
    migrations.run(conn)
    # Empty the registry first: the events are in memory and this process may
    # be a restart of one that had them. `load_all` re-registers every pack it
    # accepts; anything left over from a previous pass would be a duplicate.
    events.reset()
    if register_types is not None:
        register_types()
    with db.transaction(conn) as cur:
        loaded = problems.load_all(cur, root=problems_dir, now=clock.now(),
                                   on_loaded=events.on_loaded)
        invalidated = records.invalidate_all_on_restart(cur)
        filled = _backfill_submission_digests(cur)
    if filled:
        log.info("filled digests for %d submission(s) from before v8", filled)
    if invalidated:
        log.warning(
            "invalidated %d in-flight evaluation(s) from the previous run",
            invalidated,
        )
    if not loaded:
        log.error("no problems loaded from %s; the platform will be empty", problems_dir)
    return conn


def _backfill_submission_digests(cur) -> int:
    """Give every pre-v8 submission its `code_hash` and `size_bytes`.

    Lives here rather than in a migration file because both values are sha256
    and a UTF-8 byte count -- SQLite can do neither. It runs inside the same
    transaction as the rest of startup preparation, so a crash leaves the
    database with no rows half-filled.

    It is a no-op after the first start: the partial index
    `submissions_missing_digest` covers exactly the rows this selects, so on a
    database that has been started once the scan finds nothing.
    """
    # Imported here, not at module level: `core` must not depend on `versus`
    # (the whole point of the module boundaries), and startup is where the
    # two halves are allowed to meet.
    from heurena_server.versus import store

    cur.execute(
        "SELECT id, code FROM submissions WHERE code_hash IS NULL"
    )
    rows = cur.fetchall()
    for submission_id, code in rows:
        cur.execute(
            "UPDATE submissions SET code_hash=?, size_bytes=? WHERE id=?",
            (store.code_hash(code), store.size_bytes(code), submission_id),
        )
    return len(rows)
