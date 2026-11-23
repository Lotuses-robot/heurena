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
from heurena_server.core import clock, db, problems
from heurena_server.dispatch import record as records

log = logging.getLogger(__name__)


def open_and_prepare(db_path: str, *, problems_dir: str, schemas) -> "object":
    """Open a connection and leave it ready to serve. Never raises for a bad pack."""
    conn = db.connect(db_path)
    db.create_schema(conn, schemas)
    migrations.run(conn)
    with db.transaction(conn) as cur:
        loaded = problems.load_all(cur, root=problems_dir, now=clock.now())
        invalidated = records.invalidate_all_on_restart(cur)
    if invalidated:
        log.warning(
            "invalidated %d in-flight evaluation(s) from the previous run",
            invalidated,
        )
    if not loaded:
        log.error("no problems loaded from %s; the platform will be empty", problems_dir)
    return conn
