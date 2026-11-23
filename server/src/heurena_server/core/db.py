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
    """
    if conn.execute("PRAGMA user_version").fetchone()[0] != 0:
        return False
    from heurena_server import migrations

    for schema in schemas:
        conn.executescript(schema)
    conn.execute(f"PRAGMA user_version={migrations.latest_version()}")
    return True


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