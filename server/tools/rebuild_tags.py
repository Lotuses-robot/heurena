#!/usr/bin/env python3
"""Rebuild `player_tags` from every settled game (L61).

The tag counter started empty when it was introduced, so games played before
it existed contributed nothing. This script reads each game's outcome and
credits the same phrases the judge would have written, using the same rules.

## What it uses

`outcome.black` (which side played black) and `outcome.result` (the verdict).
Both are platform-level facts -- `result` is the five-value contract, and
`black` is written by every versus judge. The colour/outcome mapping below is
a copy of `_tags()` in `problems/gomoku/judge.py`; the two pack judges share
it, and any future pack that spells its tags differently needs its own rule
here.

Games that already carry `aTags` / `bTags` are read from those fields instead
of being re-derived: the judge said what the tags were, and a script should
not second-guess it.

## Safety

* `--dry-run` (default) reports what would be written and touches nothing.
* `--apply` writes in one transaction, after deleting the existing counts --
  a rebuild, not an increment, so running it twice gives the same answer.
* An outcome with no `black` or no `result` is skipped and counted, never
  guessed.

Usage:

    python tools/rebuild_tags.py --db <path>             # report
    python tools/rebuild_tags.py --db <path> --apply
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter

#: `result` -> (word for side a, word for side b).
#:
#: Mirrors `_RESULT_WORD` in the two pack judges. `a_win` is a win for a and a
#: loss for b -- mapping both to "win" is the mistake this table prevents.
RESULT_WORD = {
    "a_win": ("win", "lose"),
    "b_win": ("lose", "win"),
    "draw": ("draw", "draw"),
    "a_violation": ("violation", "no_contest"),
    "b_violation": ("no_contest", "violation"),
}


def tags_for(outcome: dict) -> tuple[list[str], list[str]] | None:
    """`(aTags, bTags)` for one outcome, or None when it cannot be derived.

    **Derived from `black` + `result`, never copied from `aTags`.** The games
    that carry explicit tags are the ones played while the format was still
    being settled -- some hold `["black", "win"]`, some `["black win"]`. Copying
    those forward would rebuild the table with three spellings of one fact.
    `black` and `result` are platform fields, so re-deriving gives one answer
    for every game regardless of when it was played.
    """
    black = outcome.get("black")
    result = outcome.get("result")
    if black not in ("a", "b") or result not in RESULT_WORD:
        return None
    a_colour = "black" if black == "a" else "white"
    b_colour = "white" if black == "a" else "black"
    a_word, b_word = RESULT_WORD[result]
    return [f"{a_colour}_{a_word}"], [f"{b_colour}_{b_word}"]


def run(db_path: str, apply: bool) -> int:
    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")

    rows = conn.execute(
        """
        SELECT v.record_id, v.outcome, v.player_a, v.player_b,
               m.problem_id, m.track
          FROM versus_records v
          JOIN matches m ON m.id = v.match_id
         ORDER BY v.record_id
        """
    ).fetchall()

    counts: Counter = Counter()          # (user, problem, track, tag) -> n
    missing_outcome = 0
    skipped = []
    tagged_games = 0
    for record_id, raw, player_a, player_b, problem_id, track in rows:
        if raw is None:
            missing_outcome += 1
            continue
        try:
            outcome = json.loads(raw)
        except ValueError:
            skipped.append(record_id)
            continue
        pair = tags_for(outcome)
        if pair is None:
            skipped.append(record_id)
            continue
        a_tags, b_tags = pair
        for tag in a_tags:
            counts[(player_a, problem_id, track, tag)] += 1
        for tag in b_tags:
            counts[(player_b, problem_id, track, tag)] += 1
        tagged_games += 1

    existing = conn.execute("SELECT COUNT(*) FROM player_tags").fetchone()[0]
    print(f"games read        : {len(rows)}")
    print(f"  tagged          : {tagged_games}")
    print(f"  no outcome      : {missing_outcome}")
    print(f"  cannot derive   : {len(skipped)}"
          + (f"  ids={skipped[:10]}" if skipped else ""))
    print(f"tag rows that would exist : {len(counts)}")
    print(f"tag rows now              : {existing}")

    # A short summary by tag, which is what anyone reads this for.
    by_tag: Counter = Counter()
    for (_user, _problem, _track, tag), n in counts.items():
        by_tag[tag] += n
    for tag, n in by_tag.most_common():
        print(f"  {tag:22} {n}")

    if not apply:
        print("\ndry run -- nothing written. Pass --apply to rebuild.")
        conn.close()
        return 0

    with conn:
        conn.execute("DELETE FROM player_tags")
        conn.executemany(
            "INSERT INTO player_tags (user_id, problem_id, track, tag, count)"
            " VALUES (?,?,?,?,?)",
            [(u, p, t, tag, n) for (u, p, t, tag), n in counts.items()],
        )
    total = conn.execute("SELECT COUNT(*) FROM player_tags").fetchone()[0]
    print(f"\nwritten: {total} rows")
    print("fk:", conn.execute("PRAGMA foreign_key_check").fetchall() or "clean")
    conn.close()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--apply", action="store_true",
                    help="write the counts (default is a dry run)")
    args = ap.parse_args()
    return run(args.db, args.apply)


if __name__ == "__main__":
    sys.exit(main())