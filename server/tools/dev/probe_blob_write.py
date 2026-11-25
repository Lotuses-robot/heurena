"""Storing a 64 MiB blob in SQLite: how long, and how much does the file grow?

The submission is stored as a BLOB in the same database as everything else.
Two things matter:
  * the write blocks the request (the server is one event loop)
  * the database file grows, and the backup is a whole-file copy

Measured on the native disk, in a temp file -- NOT on /mnt/d, where SQLite
locking is unreliable (CLAUDE.md).
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import time

MiB = 1024 * 1024


def main() -> int:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        conn = sqlite3.connect(path, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""
            CREATE TABLE submissions (
                id INTEGER PRIMARY KEY,
                user_id INTEGER,
                code TEXT,
                model BLOB
            )
        """)

        print("=" * 70)
        print("WRITING A model BLOB INTO SQLITE")
        print("=" * 70)
        print(f"  {'size':>10} {'insert':>10} {'file growth':>13} "
              f"{'read back':>11}")
        print("  " + "-" * 48)

        for mib in (1, 8, 16, 24, 64):
            blob = os.urandom(mib * MiB)
            before = os.path.getsize(path)

            t0 = time.perf_counter()
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO submissions (user_id, code, model)"
                " VALUES (1, 'x', ?)", (blob,))
            conn.execute("COMMIT")
            insert_ms = (time.perf_counter() - t0) * 1000

            growth = os.path.getsize(path) - before

            row = conn.execute(
                "SELECT model FROM submissions ORDER BY id DESC LIMIT 1"
            ).fetchone()
            t0 = time.perf_counter()
            _ = row[0]
            read_ms = (time.perf_counter() - t0) * 1000
            assert len(_) == len(blob)

            print(f"  {mib:7} MiB {insert_ms:8.1f}ms {growth/MiB:11.1f} MiB "
                  f"{read_ms:9.2f}ms")

        print()
        print("=" * 70)
        print("WHAT THIS MEANS")
        print("=" * 70)
        print("""
  The write is synchronous and holds the database's write lock for its whole
  duration. While it runs, no match can be created, no result settled, and
  no other submission stored -- the server has one connection and one writer.

  A 64 MiB insert therefore pauses the platform for the measured time. That
  is the cost of a big upload, and it is paid by everybody, not just the
  uploader.
""")
        conn.close()
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(path + suffix)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())