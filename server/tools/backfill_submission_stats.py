#!/usr/bin/env python3
"""Backfill `submission_a` / `submission_b` and rebuild `submission_stats`.

Migration 007 adds the columns and the table but cannot fill them: each game's
submission ids live in `records.files` as JSON, and the counts have to be
derived from each outcome. Both are per-row work, which SQL cannot express.

## What it does

1. For every `versus_records` row with no `submission_a`, read the ids out of
   the game's `records.files` reference and write both columns.
2. Clear `submission_stats` and rebuild it from every settled game, using the
   same rule settlement uses: the platform's outcome word per side, plus the
   pack's own tags from `aTags` / `bTags`.

Step 2 re-derives rather than copies: games played while the tag format was
still moving carry spellings like `["black", "win"]`, and copying those
forward would rebuild the table with three spellings of one fact.

## Safety

* `--dry-run` (default) reports and touches nothing.
* `--apply` writes in one transaction.
* A game whose `files` holds code rather than a reference (written before
  L63 and never converted) is resolved by matching the code against
  `submissions`; one that cannot be matched is skipped and counted.

Usage:

    python tools/backfill_submission_stats.py --db <path>
    python tools/backfill_submission_stats.py --db <path> --apply
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter

#: The **platform's** outcome words. Mirrors `versus.settle.OUTCOME_WORDS`;
#: a violation names the side that caused it.
OUTCOME_WORDS = {
    "a_win": ("win", "loss"),
    "b_win": ("loss", "win"),
    "draw": ("draw", "draw"),
    "a_violation": ("violation", "no_contest"),
    "b_violation": ("no_contest", "violation"),
}

#: The **pack's** words, which are not the same vocabulary. Mirrors
#: `problems/gomoku/judge.py`'s `_RESULT_WORD` -- note `lose`, not `loss`.
#: The two are counted side by side and never derived from each other (L64).
PACK_WORDS = {
    "a_win": ("win", "lose"),
    "b_win": ("lose", "win"),
    "draw": ("draw", "draw"),
    "a_violation": ("violation", "no_contest"),
    "b_violation": ("no_contest", "violation"),
}


def _id_from(value, cur, user_id, problem_id, track):
    """A submission id from a `files` entry, which is either a reference or code."""
    if isinstance(value, dict) and "submissionId" in value:
        return value["submissionId"]
    if isinstance(value, str):
        row = cur.execute(
            "SELECT id FROM submissions WHERE user_id=? AND problem_id=?"
            " AND track=? AND code=?", (user_id, problem_id, track, value)
        ).fetchone()
        return row[0] if row else None
    return None


def run(db_path: str, apply: bool) -> int:
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    cur = conn.cursor()

    rows = cur.execute(
        """
        SELECT v.record_id, v.outcome, v.player_a, v.player_b,
               m.problem_id, m.track, r.files,
               v.submission_a, v.submission_b
          FROM versus_records v
          JOIN matches m ON m.id = v.match_id
          JOIN records r ON r.id = v.record_id
         ORDER BY v.record_id
        """
    ).fetchall()
    print(f"games: {len(rows)}")

    column_writes = []          # (sub_a, sub_b, record_id)
    counts: Counter = Counter()  # (submission_id, tag) -> n
    skipped = []
    resolved_from_code = 0

    for (record_id, raw, player_a, player_b, problem_id, track, files_json,
         sub_a, sub_b) in rows:
        files = json.loads(files_json)
        if sub_a is None or sub_b is None:
            a_val = files.get("player_a.py")
            b_val = files.get("player_b.py")
            sub_a = sub_a if sub_a is not None else _id_from(
                a_val, cur, player_a, problem_id, track)
            sub_b = sub_b if sub_b is not None else _id_from(
                b_val, cur, player_b, problem_id, track)
            if isinstance(a_val, str) or isinstance(b_val, str):
                resolved_from_code += 1
            if sub_a is None or sub_b is None:
                skipped.append(record_id)
                continue
            column_writes.append((sub_a, sub_b, record_id))
        elif (sub_a, sub_b) == (None, None):
            skipped.append(record_id)
            continue

        if raw is None:
            continue

        outcome = json.loads(raw)
        verdict = outcome.get("result")
        if verdict not in OUTCOME_WORDS:
            skipped.append(record_id)
            continue
        a_word, b_word = OUTCOME_WORDS[verdict]
        counts[(sub_a, a_word)] += 1
        counts[(sub_b, b_word)] += 1
        # The pack's tags are **re-derived**, not copied from `aTags`.
        # Games played while the format was still moving carry spellings like
        # `["black", "win"]` and `"black win"`; copying those would rebuild
        # the table with three spellings of one fact.
        black = outcome.get("black")
        if black in ("a", "b"):
            a_colour = "black" if black == "a" else "white"
            b_colour = "white" if black == "a" else "black"
            a_pack, b_pack = PACK_WORDS[verdict]
            counts[(sub_a, f"{a_colour}_{a_pack}")] += 1
            counts[(sub_b, f"{b_colour}_{b_pack}")] += 1

    print(f"  columns to write      : {len(column_writes)}"
          f"  ({resolved_from_code} by matching code)")
    print(f"  submission_stats rows : {len(counts)}")
    print(f"  skipped               : {len(skipped)}"
          + (f"  ids={skipped[:10]}" if skipped else ""))

    if not apply:
        print("\ndry run -- nothing written. Pass --apply to backfill.")
        conn.close()
        return 0

    with conn:
        conn.executemany(
            "UPDATE versus_records SET submission_a=?, submission_b=?"
            " WHERE record_id=?", column_writes)
        conn.execute("DELETE FROM submission_stats")
        conn.executemany(
            "INSERT INTO submission_stats (submission_id, tag, count)"
            " VALUES (?,?,?)", [(*key, n) for key, n in counts.items()])

    print("\nwritten.")
    print("  rows with submission_a:", cur.execute(
        "SELECT COUNT(*) FROM versus_records WHERE submission_a IS NOT NULL"
    ).fetchone()[0])
    print("  submission_stats rows :", cur.execute(
        "SELECT COUNT(*) FROM submission_stats").fetchone()[0])
    print("  fk:", cur.execute("PRAGMA foreign_key_check").fetchall() or "clean")
    conn.close()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--apply", action="store_true",
                    help="write the backfill (default is a dry run)")
    args = ap.parse_args()
    return run(args.db, args.apply)


if __name__ == "__main__":
    sys.exit(main())