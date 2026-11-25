"""A lifetime upload budget per (user, problem): what does 256 MiB buy?

The proposal: each user may upload at most N bytes of data.bin for one
problem, counted cumulatively. That is a *strategic resource*, not a storage
guard -- the player spends it.

Whether it works depends on how much a training player actually wants to
submit. This looks at the real submission history to see what iteration
looks like today, then converts budgets into "how many models".

Run from the repo root:

    python server/tools/dev/probe_upload_budget.py
"""

from __future__ import annotations

import sqlite3

DB = "file:C:/Users/robot/heurena-data/heurena.db?mode=ro"

MiB = 1024 * 1024

#: Model sizes measured in probe_model_export_size.py (fp16 + compressed).
MODELS = [
    ("小实验 326k 参数", 0.6),
    ("128x10 1.6M 参数", 2.8),
    ("192x12 4.1M 参数", 7.2),
    ("256x16 9.6M 参数", 16.8),
    ("384x20 26.7M 参数", 46.9),
]

BUDGETS = [64, 128, 256, 512, 1024]


def main() -> int:
    conn = sqlite3.connect(DB, uri=True, timeout=5)

    print("=" * 76)
    print("HOW OFTEN DO PLAYERS RESUBMIT? (real history)")
    print("=" * 76)
    rows = list(conn.execute(
        "SELECT user_id, problem_id, COUNT(*) n, SUM(size_bytes) total"
        " FROM submissions GROUP BY user_id, problem_id ORDER BY n DESC"))
    print(f"  {'user':>5} {'problem':>16} {'subs':>5} {'total bytes':>12}")
    for uid, pid, n, total in rows[:8]:
        print(f"  {uid:5} {pid:>16} {n:5} {(total or 0)/1024:11.0f} KiB")
    print()
    worst = rows[0][2] if rows else 0
    print(f"  Most submissions by one player on one problem: {worst}")
    print("  (code only today -- there is no data.bin yet)")
    print()

    print("=" * 76)
    print("WHAT A 256 MiB LIFETIME BUDGET BUYS")
    print("=" * 76)
    print(f"  {'model':>24} {'size':>8} {'submissions at 256 MiB':>24}")
    print("  " + "-" * 58)
    for label, size in MODELS:
        print(f"  {label:>24} {size:7.1f}M {int(256 / size):24}")
    print()
    print("  A player who trains seriously will submit dozens of times.")
    print("  At full size that is 10 shots. Mixed with small experiments,")
    print("  more -- but every submission is a withdrawal from the budget.")
    print()

    print("=" * 76)
    print("BUDGET vs A REALISTIC TRAINING ARC")
    print("=" * 76)
    # What a player plausibly does over a few weeks.
    arc = [
        ("探索：小网络试结构", 25, 1.5),
        ("调参：中等网络", 15, 7.2),
        ("定型：接近最终大小", 8, 16.8),
        ("最终版本", 3, 16.8),
    ]
    total = sum(n * size for _, n, size in arc)
    print(f"  {'phase':>26} {'subs':>6} {'each':>8} {'spent':>10}")
    for label, n, size in arc:
        print(f"  {label:>26} {n:6} {size:7.1f}M {n*size:9.1f}M")
    print("  " + "-" * 56)
    print(f"  {'total':>26} {sum(n for _, n, _ in arc):6} "
          f"{'':>8} {total:9.1f}M")
    print()
    print(f"  That arc spends {total:.0f} MiB.")
    for b in BUDGETS:
        mark = "ok" if b >= total else f"short by {total-b:.0f} MiB"
        print(f"    budget {b:5} MiB -> {mark}")
    print()

    print("=" * 76)
    print("THE TRAP: BUDGET SPENT ON LEARNING IS GONE")
    print("=" * 76)
    print("""
  A newcomer's first ten submissions are worse than their twentieth. Under a
  lifetime budget, the ten worst ones cost exactly as much as the ten best.

  That is a real design tension, not a bug. It is the same shape as a contest
  where you get N submissions: it rewards deciding carefully, and punishes
  exploring. Whether that is the game you want is a choice, not a defect.

  The mitigations, in increasing order of kindness:
    a. make the budget large enough that a normal arc fits (512 MiB+)
    b. let a player reclaim the bytes of a submission they explicitly delete
    c. count only what is currently stored, not what was ever uploaded
""")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())