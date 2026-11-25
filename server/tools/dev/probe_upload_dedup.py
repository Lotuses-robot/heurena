"""Were those 40 submissions 40 different programs, or resubmissions of the same?

This matters for an upload budget: if players iterate by trial and error, a
lifetime budget charges them for their search. If they mostly resubmit the
same bytes, a deduplication rule would make the budget nearly free.
"""

import sqlite3

conn = sqlite3.connect("file:C:/Users/robot/heurena-data/heurena.db?mode=ro",
                       uri=True, timeout=5)

print("=" * 76)
print("ARE RESUBMISSIONS DISTINCT? (by code_hash)")
print("=" * 76)
rows = list(conn.execute(
    "SELECT user_id, problem_id, track, COUNT(*) n, COUNT(DISTINCT code_hash) d"
    " FROM submissions GROUP BY user_id, problem_id, track"
    " ORDER BY n DESC LIMIT 10"))
print(f"  {'user':>5} {'problem':>16} {'track':>6} {'subs':>5} {'distinct':>9} "
      f"{'repeats':>8}")
for uid, pid, track, n, d in rows:
    print(f"  {uid:5} {pid:>16} {track:>6} {n:5} {d:9} {n-d:8}")

print()
total = conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]
distinct = conn.execute(
    "SELECT COUNT(*) FROM (SELECT DISTINCT user_id, problem_id, track, code_hash"
    " FROM submissions)").fetchone()[0]
print(f"  overall: {total} submissions, {distinct} distinct (user,problem,track,hash)")
print(f"  -> {total - distinct} were exact re-uploads "
      f"({(total-distinct)/total*100:.0f}%)")

print()
print("=" * 76)
print("WHAT THIS MEANS FOR A LIFETIME BUDGET")
print("=" * 76)
print("""
  If a player re-uploads identical bytes, deduplication is free to implement
  for code (`code_hash` already exists) and would be free for data.bin too
  (hash the blob). A budget that charges once per distinct blob is much
  kinder than one that charges per request, and is just as easy to enforce.

  The remaining question is the honest one: a contestant who trains will
  produce genuinely different weights every time. No dedup helps there.
""")

print("=" * 76)
print("HOW BIG IS ONE 256 MiB BUDGET IN PRACTICE?")
print("=" * 76)
print("""
  Measured model sizes (fp16 + compressed, realistic head):
    1.6M params  2.8 MiB
    4.1M params  7.2 MiB
    9.6M params 16.8 MiB
   26.7M params 46.9 MiB

  At 256 MiB a player can:
    - submit a 9.6M-param net 15 times, or
    - submit a 26.7M-param net 5 times, or
    - submit small experiments hundreds of times and the final net a few

  A 26.7M-param net is the largest the CPU budget allows (88% of a 5 s
  budget). Five final attempts at that size is thin but not absurd -- real
  training would checkpoint rarely.
""")
conn.close()