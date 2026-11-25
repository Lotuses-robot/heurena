"""What does a per-problem data.bin quota actually cost, with resubmissions?

The proposal: one main file plus an optional `data.bin`, with a per-problem
cap on the total. Whether that works depends on a detail in the current code
that is easy to miss:

    store.submit()  sets is_active=0 on the old row and INSERTs a new one.
    The old row stays.

`is_active` is two matches' worth of history: a match re-reading a record
still resolves the submission id it snapshotted. So "the quota is the sum of
every data.bin this player ever submitted on this problem" is unbounded in
time -- and a neural player resubmits a lot, because that is how training
works.

This computes what the quota means under the two possible readings.
"""

from __future__ import annotations

import sqlite3

#: What a trained model plausibly weighs, compressed (float16 + zlib).
SCENARIOS = [
    ("toy net, 200k params fp16", 200_000 * 2),
    ("1.5M params fp16", 1_500_000 * 2),
    ("9.4M params fp16", 9_400_000 * 2),
    ("26M params fp16", 26_000_000 * 2),
]

#: A player trains for weeks and resubmits as the net improves.
RESUBMITS = (10, 30, 100, 300)

DB = "file:C:/Users/robot/heurena-data/heurena.db?mode=ro"


def history() -> tuple[int, int, int]:
    """(submissions, users, max submissions by one user on one problem)."""
    conn = sqlite3.connect(DB, uri=True, timeout=5)
    try:
        total = conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]
        users = conn.execute("SELECT COUNT(DISTINCT user_id) FROM submissions"
                             ).fetchone()[0]
        worst = conn.execute(
            "SELECT user_id, problem_id, track, COUNT(*) n FROM submissions"
            " GROUP BY user_id, problem_id, track ORDER BY n DESC LIMIT 1"
        ).fetchone()
        return total, users, worst[3] if worst else 0
    finally:
        conn.close()


def main() -> int:
    total, users, worst = history()
    print("=" * 76)
    print("CURRENT SUBMISSION BEHAVIOUR")
    print("=" * 76)
    print(f"  submissions in the live database : {total}")
    print(f"  distinct users                   : {users}")
    print(f"  most submissions by one player on one (problem, track): {worst}")
    print()
    print("  store.py:44  UPDATE submissions SET is_active=0  (old row stays)")
    print("  store.py:47  INSERT a new row")
    print("  -> every resubmission keeps its data forever")
    print()

    print("=" * 76)
    print("READING A: the quota is the sum of everything ever submitted")
    print("=" * 76)
    print("  What a neural player would hit:")
    print()
    print(f"  {'model':28} " + "".join(f"{r:>8} subs" for r in RESUBMITS))
    for label, size in SCENARIOS:
        row = f"  {label:28} "
        for r in RESUBMITS:
            gb = size * r / 1024**3
            row += f"{gb:9.2f}GB"
        print(row)
    print()
    print("  A 9.4M-param net resubmitted 100 times = 1.75 GB of history.")
    print("  Any quota low enough to protect storage blocks that player.")

    print()
    print("=" * 76)
    print("READING B: the quota counts only the ACTIVE submission")
    print("=" * 76)
    print("  Then the cap is a per-submission size limit, and the quota")
    print("  number barely matters -- one data.bin cannot exceed it anyway.")
    print("  The real control becomes: how much HISTORY do you keep?")
    print()
    for label, size in SCENARIOS:
        print(f"  {label:28} {size / 1024**2:6.1f} MB per submission")

    print()
    print("=" * 76)
    print("THE PROBLEM WITH READING A")
    print("=" * 76)
    print("""
  A quota on cumulative history punishes exactly the behaviour the format
  is meant to enable. Training is iterative: a player improves the net and
  resubmits. Charging for every old copy means the format works for the
  first few submissions and then stops.

  And the old copies are not free anyway -- they are already held for the
  records that reference them. The question is not "should we keep them"
  but "who pays for them".
""")

    print("=" * 76)
    print("THREE WAYS TO MAKE THE QUOTA MEAN SOMETHING")
    print("=" * 76)
    print("""
  1. Quota = active submission only, plus a separate hard cap on stored
     history (say 10x the quota). Old data is kept while some record still
     references it; beyond that the blob is dropped and the record says so.

  2. Quota = active submission, and a *cooldown* instead: no more than N
     resubmissions per day. Simple, but punishes legitimate iteration.

  3. Quota = active submission, and the old blobs are deleted as soon as no
     record references them. Matches how `submissions.is_active` already
     works; the records keep the snapshot they need through `records.files`.
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())