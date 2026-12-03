#!/usr/bin/env python3
"""Rewrite old `records.files` from code to submission references (L63).

Before L63 every record carried a full copy of both players' programs. On the
live database that was 2190 rows and 121.6 MB, 86% of it duplicated: a match
of ten games copies the same pair of programs ten times.

This script converts the rows written before the change. It is a one-off, not
a schema migration: the work is a per-row reverse lookup (code -> submission
id), which `migrations/` cannot express -- that mechanism runs `.sql` files.

## How a row is matched

For each `player_X.py` value that is still code, find the submission row with

    user_id = the player on that side
    problem_id / track = the match's
    code = the exact bytes

`submissions.code` is never updated in place (a resubmission inserts a new
row), so the match is exact and stable. If a row cannot be matched it is
**left alone**: the resolver passes literal files through unchanged, so a
mixed table stays correct -- it simply does not shrink as much.

## Safety

* `--dry-run` (default) reports what would change and touches nothing.
* `--apply` writes in one transaction and prints before/after sizes.
* `VACUUM` is a separate flag: it rewrites the whole file and needs free disk
  roughly equal to the database's current size.

Usage:

    python tools/migrate_file_refs.py --db <path>            # report
    python tools/migrate_file_refs.py --db <path> --apply
    python tools/migrate_file_refs.py --db <path> --apply --vacuum
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys


def _rows(conn):
    """Every record with the context needed to resolve its files."""
    return conn.execute(
        """
        SELECT r.id, r.files, m.problem_id, m.track, v.player_a, v.player_b
          FROM records r
          LEFT JOIN versus_records v ON v.record_id = r.id
          LEFT JOIN matches m ON m.id = v.match_id
         ORDER BY r.id
        """
    ).fetchall()


def _convert(conn, record_id, files, problem_id, track, player_a, player_b):
    """The new `files` value, or None when this row cannot be converted.

    A value that is already a reference (a dict with `submissionId`) is kept
    as is, so a half-converted table converges instead of erroring.
    """
    out = {}
    for name, value in files.items():
        if not name.startswith("player_"):
            # `heurena.json` and anything else a problem type stored: pass
            # through, it was never code.
            out[name] = value
            continue
        if isinstance(value, dict):
            out[name] = value
            continue
        if problem_id is None:
            return None
        user_id = player_a if name == "player_a.py" else player_b
        hit = conn.execute(
            "SELECT id FROM submissions"
            " WHERE user_id=? AND problem_id=? AND track=? AND code=?",
            (user_id, problem_id, track, value),
        ).fetchone()
        if hit is None:
            return None
        out[name] = {"submissionId": hit[0]}
    return out


def run(db_path: str, apply: bool, vacuum: bool) -> int:
    size_before = os.path.getsize(db_path)
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")

    converted, already, skipped = 0, 0, []
    updates = []
    for (record_id, raw, problem_id, track, player_a,
         player_b) in _rows(conn):
        files = json.loads(raw)
        players = {k: v for k, v in files.items() if k.startswith("player_")}
        if players and all(isinstance(v, dict) for v in players.values()):
            already += 1
            continue
        new = _convert(conn, record_id, files, problem_id, track,
                       player_a, player_b)
        if new is None:
            skipped.append(record_id)
            continue
        updates.append((json.dumps(new, ensure_ascii=False), record_id))
        converted += 1

    print(f"records total     : {converted + already + len(skipped)}")
    print(f"  to convert      : {converted}")
    print(f"  already a ref   : {already}")
    print(f"  cannot convert  : {len(skipped)}"
          + (f"  ids={skipped[:10]}" if skipped else ""))
    print(f"file size before  : {size_before / 1024 / 1024:.1f} MB")

    if not apply:
        print("\ndry run -- nothing written. Pass --apply to convert.")
        conn.close()
        return 0

    with conn:
        conn.executemany("UPDATE records SET files=? WHERE id=?", updates)

    # Recompute: `files` is shorter, but SQLite keeps the freed pages.
    size_after = os.path.getsize(db_path)
    print(f"file size after   : {size_after / 1024 / 1024:.1f} MB")

    if vacuum:
        print("\nVACUUM (rewrites the file; needs free disk) ...")
        conn.execute("VACUUM")
        print(f"file size vacuumed: {os.path.getsize(db_path) / 1024 / 1024:.1f} MB")

    bad = conn.execute("PRAGMA integrity_check").fetchone()[0]
    print("integrity         :", bad)
    conn.close()
    return 0 if bad == "ok" else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--apply", action="store_true",
                    help="write the change (default is a dry run)")
    ap.add_argument("--vacuum", action="store_true",
                    help="reclaim the freed pages afterwards")
    args = ap.parse_args()
    return run(args.db, args.apply, args.vacuum)


if __name__ == "__main__":
    sys.exit(main())