"""How long is a real game? The number every budget divides by.

Every earlier estimate assumed a full 225-move game. Production says
otherwise, and the difference is 7x -- enough to change what a neural
submission can afford.

Run from the repo root, pointing at the live database:

    HEURENA_DB=C:/Users/robot/heurena-data/heurena.db \
        python server/tools/dev/probe_game_length.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import statistics as st
import sys

DB = os.environ.get("HEURENA_DB")
if not DB:
    print("set HEURENA_DB to the database path", file=sys.stderr)
    raise SystemExit(2)

conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)

per_side = []
for (raw,) in conn.execute(
        "SELECT outcome FROM versus_records WHERE outcome IS NOT NULL"):
    try:
        outcome = json.loads(raw)
    except (TypeError, ValueError):
        continue
    timing = outcome.get("timing")
    if not isinstance(timing, dict):
        continue
    a = (timing.get("a") or {}).get("moves")
    b = (timing.get("b") or {}).get("moves")
    if isinstance(a, int) and isinstance(b, int) and a + b > 0:
        per_side.append((a, b))

if not per_side:
    print("no games with timing data", file=sys.stderr)
    raise SystemExit(1)

totals = sorted(a + b for a, b in per_side)
bigger = sorted(max(a, b) for a, b in per_side)
p95 = bigger[int(len(bigger) * 0.95)]

print("=" * 72)
print(f"REAL GAME LENGTH ({len(totals)} games with timing data)")
print("=" * 72)
print(f"  total moves per game   median {st.median(totals):5.0f}   "
      f"p95 {totals[int(len(totals)*0.95)]:5.0f}   max {max(totals)}")
print(f"  moves for ONE side     median {st.median(bigger):5.0f}   "
      f"p95 {p95:5.0f}   max {max(bigger)}")
print()
print("  A neural player makes at most ~%d decisions per game, not 225."
      % p95)
print("  That is the divisor the CPU budget has to use.")
print()
for budget in (5_000, 10_000, 20_000):
    naive = budget / 225
    real = budget / p95
    print(f"    budget {budget:6} ms -> {naive:6.1f} ms/move if 225 moves, "
          f"{real:6.1f} ms/move in reality ({real/naive:4.1f}x more)")
conn.close()