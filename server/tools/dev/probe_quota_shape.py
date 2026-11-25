#!/usr/bin/env python3
"""How big is the quota query's working set, really?

Deciding between "add a track column to the WHERE clause" and "build a
separate quota table" needs the actual numbers, not a feeling. Reads a
production backup and reports the shape the query would scan.
"""

import sqlite3
import sys

BACKUP = "/mnt/d/Fatalis/Projects/Heurena/server/backups/heurena-pre-L68-20261124-212310.db"


def main() -> int:
    conn = sqlite3.connect(BACKUP)
    q = conn.execute

    total = q("SELECT COUNT(*) FROM submissions").fetchone()[0]
    pairs = q("SELECT COUNT(*) FROM (SELECT DISTINCT user_id, problem_id"
              " FROM submissions)").fetchone()[0]
    worst = q("SELECT MAX(n) FROM (SELECT COUNT(*) n FROM submissions"
              " GROUP BY user_id, problem_id)").fetchone()[0]
    tracks = q("SELECT track, COUNT(*) FROM submissions GROUP BY track").fetchall()

    print(f"submissions total      {total}")
    print(f"user x problem pairs   {pairs}")
    print(f"most rows in one pair  {worst}")
    print("per track:")
    for track, count in tracks:
        print(f"  {track:12} {count}")

    # What the new query would touch, for the heaviest pair.
    heaviest = q(
        "SELECT user_id, problem_id, COUNT(*) n FROM submissions"
        " GROUP BY user_id, problem_id ORDER BY n DESC LIMIT 1").fetchone()
    if heaviest:
        uid, pid, n = heaviest
        print(f"\nheaviest pair: user {uid} problem {pid} -> {n} rows")
        for track, count in q(
                "SELECT track, COUNT(*) FROM submissions"
                " WHERE user_id=? AND problem_id=? GROUP BY track",
                (uid, pid)).fetchall():
            print(f"  {track:12} {count} rows")

    # Does an index on (user_id, problem_id) already exist, and would the
    # track-narrowed query still use it?
    print("\nindexes on submissions:")
    for row in q("SELECT name, sql FROM sqlite_master"
                 " WHERE type='index' AND tbl_name='submissions'").fetchall():
        print(f"  {row[0]}: {row[1]}")

    return 0


if __name__ == "__main__":
    sys.exit(main())