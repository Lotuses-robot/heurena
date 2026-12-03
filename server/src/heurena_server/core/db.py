"""The database connection, and the one way to run a transaction.

`isolation_level=None` puts sqlite3 in autocommit mode, so a single statement is
its own transaction. Multi-statement work has to say so explicitly -- that is
what `transaction()` is for, and why the functions in `dispatch.record` take a
cursor rather than opening one.
"""

import sqlite3
from contextlib import contextmanager
from typing import Iterator




def connect(path: str) -> sqlite3.Connection:
    """Open the connection, with the pragmas the rest of the server assumes."""
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=True)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def create_schema(conn: sqlite3.Connection, schemas: tuple[str, ...]) -> bool:
    """Apply `schemas` if this database has none yet. Returns whether it did.

    `user_version` is the flag: zero means never initialised. Without the check
    a second start would fail on "table users already exists" -- which is what
    happened the first time this ran against a prepared database.

    A fresh database is created at the **latest** migration version, not at 1:
    the schema files are kept current, so building them here is the same end
    state an upgraded database reaches. Only an existing database goes through
    `migrations.run` (see lifecycle).

    The caller decides the order (api/app.py). Keeping the list out of this
    module is what lets core stay unaware of the versus tables.

    **An existing database still gets every schema applied, idempotently.**
    That is not belt-and-braces: it is the only way a *new problem type's*
    tables can appear on an upgraded database. Migrations describe changes to
    tables that already exist; a type added after the fact has no history to
    migrate, and its `schema.sql` is the definition. Measured 2026-11-29: a
    production-shaped v11 database migrated to v12 started serving, then
    answered `no such table: engineering_problem_state` on the first problem
    list, because nothing had ever created it.

    Every schema file is therefore written as `CREATE TABLE IF NOT EXISTS`
    (and likewise for indexes). Applying one twice changes nothing.
    """
    from heurena_server import migrations

    created = conn.execute("PRAGMA user_version").fetchone()[0] == 0
    if created:
        for schema in schemas:
            conn.executescript(schema)
        conn.execute(f"PRAGMA user_version={migrations.latest_version()}")
        return True

    # Existing database: fill in anything a newer type brought with it. The
    # version is left alone -- migrations own it.
    for schema in schemas:
        conn.executescript(schema)
    return False


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Cursor]:
    """Run a block atomically. Nested use joins the outer transaction.

    IMMEDIATE rather than the default DEFERRED: it takes the write lock up
    front, so a transaction that both reads and writes cannot fail halfway
    through with "database is locked".
    """
    if conn.in_transaction:
        yield conn.cursor()
        return
    cur = conn.cursor()
    cur.execute("BEGIN IMMEDIATE")
    try:
        yield cur
    except BaseException:
        conn.rollback()
        raise
    conn.commit()