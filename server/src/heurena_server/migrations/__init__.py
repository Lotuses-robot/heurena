"""Schema upgrades, run once per database on startup.

`user_version` is the whole bookkeeping: 0 means "never initialised" and
`db.create_schema` handles that case, N means "built at or upgraded to N", and
every entry in `MIGRATIONS` above N still has to run.

**Why this exists.** `create_schema` only builds tables when the version is 0,
so changing a `schema.sql` did nothing to a database that already existed. The
first change that needed `ALTER TABLE` on a live database (tracks, L48) would
have failed at startup with a missing column and no path forward except
rebuilding by hand. This module is that path, and it is the only place that
should ever write DDL against an existing database.

**Foreign keys are off while a migration runs.** The schema files enable them
and v2 rebuilds two tables to change a primary key, which is `CREATE new`,
`COPY`, `DROP old`: with enforcement on, dropping a referenced table is either
refused or silently cascades. The pragma cannot be toggled inside a
transaction, so `run` does it outside. `PRAGMA foreign_key_check` afterwards
is what proves nothing was orphaned -- if the copy was wrong, the migration
fails here rather than at the first query that joins the table.

**One transaction per step.** SQLite's DDL is transactional, and the version
bump is written in the same transaction as the script that earns it, so a
failure halfway through leaves the database exactly at the previous version.
Without that, a retry after a partial run would start again from the top and
fail on the first `ADD COLUMN` that already happened.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

log = logging.getLogger(__name__)

_HERE = Path(__file__).parent

#: (target version, file name) in order. Append only; never renumber.
MIGRATIONS: tuple[tuple[int, str], ...] = (
    (2, "002_tracks.sql"),
    (3, "003_snapshot_record.sql"),
    (4, "004_snapshot_last_submit.sql"),
    (5, "005_reason.sql"),
    (6, "006_player_tags.sql"),
    (7, "007_submission_stats.sql"),
    (8, "008_submission_digest.sql"),
    (9, "009_submission_language.sql"),
    (10, "010_snapshot_language.sql"),
    (11, "011_models.sql"),
    (12, "012_problem_kinds.sql"),
    (13, "013_evaluation_failed.sql"),
    (14, "014_sandbox_token_hash.sql"),
)


def latest_version() -> int:
    """The version a fresh database is created at."""
    return MIGRATIONS[-1][0] if MIGRATIONS else 1


def run(conn: sqlite3.Connection) -> int:
    """Bring `conn` up to the latest version. Returns the version it ended at.

    Does nothing for a version-0 database: `create_schema` builds it at the
    latest version directly, and this function is for databases that already
    exist. The caller runs `create_schema` first.
    """
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    if current == 0:
        return 0

    pending = [(version, name) for version, name in MIGRATIONS if version > current]
    if not pending:
        return current

    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        for version, name in pending:
            sql = (_HERE / name).read_text(encoding="utf-8")
            log.info("migrating database to version %d (%s)", version, name)
            # `executescript` first commits whatever is open, then runs the
            # text as-is. Wrapping it in explicit BEGIN/COMMIT is what makes
            # the script and its version bump one atomic step; the pragma is
            # written last so it only counts if every statement succeeded.
            conn.executescript(
                "BEGIN IMMEDIATE;\n"
                + sql
                + f"\nPRAGMA user_version={version};\n"
                + "COMMIT;"
            )
            log.info("database is at version %d", version)

        orphans = conn.execute("PRAGMA foreign_key_check").fetchall()
        if orphans:
            # Leave the version where it is: the caller decides whether to
            # serve. A database with dangling references would corrupt every
            # later query, so failing loudly here is the point.
            raise RuntimeError(
                f"migration left {len(orphans)} dangling reference(s): {orphans[:5]}"
            )
    finally:
        conn.execute("PRAGMA foreign_keys=ON")

    return conn.execute("PRAGMA user_version").fetchone()[0]