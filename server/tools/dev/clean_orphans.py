#!/usr/bin/env python3
"""Remove rows that point at users who no longer exist.

Why this is needed: the new server's startup runs an integrity check and
refuses to start on dangling references. The old server did not check, and
SQLite does not enforce foreign keys unless `PRAGMA foreign_keys=ON` is set
per connection -- so these rows accumulated silently.

They are not recoverable and not useful: `sessions` for a deleted user cannot
authenticate anybody (the user is gone), and an `invite.used_by` naming a
deleted user records nothing anyone can act on.

**Deletion, not repair.** There is no user id to point them at; inventing one
would be worse than removing them.

    python tools/dev/clean_orphans.py <db>            # report only
    python tools/dev/clean_orphans.py <db> --apply
"""
import sqlite3
import sys

#: (table, column, parent table). `used_by` is nullable and means "not used
#: yet", so NULL must not be treated as dangling.
CHECKS = [
    ("sessions", "user_id", "users"),
    ("invites", "used_by", "users"),
]


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    path = argv[1]
    apply = "--apply" in argv[1:]

    conn = sqlite3.connect(path)
    q = conn.execute

    print(f"database {path}")
    print(f"mode     {'APPLY' if apply else 'report only'}")
    print()

    total = 0
    for table, column, parent in CHECKS:
        rows = q(
            f"SELECT rowid, {column} FROM {table}"
            f" WHERE {column} IS NOT NULL"
            f"   AND {column} NOT IN (SELECT id FROM {parent})"
        ).fetchall()
        if not rows:
            print(f"  {table}.{column}: clean")
            continue
        ids = sorted({r[1] for r in rows})
        print(f"  {table}.{column}: {len(rows)} row(s) -> missing {parent} {ids}")
        for rowid, value in rows:
            print(f"      rowid={rowid} {column}={value}")
        total += len(rows)

        if apply:
            q(f"DELETE FROM {table} WHERE rowid IN"
              f" (SELECT rowid FROM {table}"
              f"   WHERE {column} IS NOT NULL"
              f"     AND {column} NOT IN (SELECT id FROM {parent}))")
            print(f"      deleted {len(rows)}")

    if apply:
        conn.commit()
        print("\ncommitted")
        # Prove it: the same query must now find nothing.
        for table, column, parent in CHECKS:
            left = q(
                f"SELECT COUNT(*) FROM {table}"
                f" WHERE {column} IS NOT NULL"
                f"   AND {column} NOT IN (SELECT id FROM {parent})"
            ).fetchone()[0]
            print(f"  after {table}.{column}: {left} dangling")
    else:
        print(f"\n{total} row(s) would be deleted; pass --apply to do it")

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))