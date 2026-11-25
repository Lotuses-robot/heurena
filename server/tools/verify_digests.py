"""Check that every stored digest still describes the source beside it.

`submissions.code_hash` and `size_bytes` are written once, at insert (v8) or
by the startup backfill for rows that predate it. Nothing recomputes them, so
nothing would notice if they ever drifted -- a hand-edited row, a botched
migration, a script that wrote the columns by hand.

This is the answer to that: it recomputes both from `code` and reports any row
that disagrees. It is the same check the unit tests make, run against a real
database rather than a fixture.

    PYTHONPATH=src python tools/verify_digests.py DB [--fix]

`--fix` rewrites the rows it found, which is safe for the same reason storing
them at all is safe: `code` is the input and it cannot change. Without it the
script only reports, so it is safe to run against production for a look.

**Read-only by default, and it says what it checked.** A run with no output
other than the summary means every row agrees; that silence is the result, so
the counts are printed unconditionally.
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys


def size_bytes(code: str) -> int:
    """UTF-8 length -- deliberately not SQL's `LENGTH`, which counts characters."""
    return len(code.encode("utf-8"))


def digest(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def verify(*, path: str, fix: bool) -> int:
    conn = sqlite3.connect(f"file:{path}?mode=rw" if fix else
                           f"file:{path}?mode=ro", uri=True,
                           isolation_level=None)
    try:
        rows = conn.execute(
            "SELECT id, code, code_hash, size_bytes FROM submissions ORDER BY id"
        ).fetchall()

        null_rows = [(sid, code) for sid, code, ch, sb in rows if ch is None]
        wrong = [
            (sid, code, ch, sb, digest(code), size_bytes(code))
            for sid, code, ch, sb in rows
            if ch is not None
            and (ch != digest(code) or sb != size_bytes(code))
        ]

        print(f"database : {path}")
        print(f"submissions: {len(rows)}")
        print(f"  missing digest (pre-v8, never backfilled): {len(null_rows)}")
        print(f"  digest disagrees with source:              {len(wrong)}")

        for sid, _code, ch, sb, real_h, real_s in wrong[:20]:
            print(f"    id {sid}: stored {ch[:12]}…/{sb}B, "
                  f"actual {real_h[:12]}…/{real_s}B")
        if len(wrong) > 20:
            print(f"    … and {len(wrong) - 20} more")

        if not fix:
            if null_rows or wrong:
                print("\nrun again with --fix to rewrite them from `code`")
                return 1
            print("\nevery stored digest matches its source")
            return 0

        to_fix = [(digest(code), size_bytes(code), sid)
                  for sid, code in null_rows]
        to_fix += [(real_h, real_s, sid)
                   for sid, _c, _h, _s, real_h, real_s in wrong]
        if to_fix:
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(
                "UPDATE submissions SET code_hash=?, size_bytes=? WHERE id=?",
                to_fix,
            )
            conn.execute("COMMIT")
            print(f"\nrewrote {len(to_fix)} row(s)")
        else:
            print("\nnothing to fix")
        return 0
    finally:
        conn.close()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", help="path to the SQLite database")
    parser.add_argument("--fix", action="store_true",
                        help="rewrite rows whose digest disagrees")
    args = parser.parse_args(argv)
    return verify(path=args.path, fix=args.fix)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))