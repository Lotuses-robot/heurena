"""Is a superseded submission ever referenced by a live record?

The previous research warned that dropping an old data.bin could break a
match in flight. But `put_submission` calls `_require_not_in_match`
(versus/api.py:137), so a player cannot resubmit while queued or running.

If that guard holds, then when a submission is superseded its records are
all finished -- and the "in flight" bucket is empty by construction, not by
luck. This checks the real data and the real constraint.
"""

import sqlite3

conn = sqlite3.connect("file:C:/Users/robot/heurena-data/heurena.db?mode=ro",
                       uri=True, timeout=5)

print("=" * 76)
print("ARE THERE RECORDS IN FLIGHT AT ALL?")
print("=" * 76)
for state, n in conn.execute(
        "SELECT state, COUNT(*) FROM records GROUP BY state ORDER BY 2 DESC"):
    print(f"  {state:14} {n:6}")

print()
print("=" * 76)
print("DID ANY PLAYER EVER RESUBMIT MID-MATCH?")
print("=" * 76)
print("  A resubmission while a match is queued/running would be rejected by")
print("  put_submission. If it happened anyway (an older build, or a bug),")
print("  the submission's records and the match's `started_at` would overlap.")
print()

rows = list(conn.execute("""
    SELECT s.id, s.user_id, s.problem_id, s.track, s.submitted_at,
           m.id AS match_id, m.status, m.queued_at, m.started_at, m.finished_at
      FROM submissions s
      JOIN matches m
        ON m.user_id = s.user_id
       AND m.problem_id = s.problem_id
       AND m.track = s.track
     WHERE s.submitted_at > m.queued_at
       AND (m.finished_at IS NULL OR s.submitted_at < m.finished_at)
     ORDER BY s.submitted_at
     LIMIT 20
"""))
if not rows:
    print("  none -- no submission landed inside a match window")
else:
    print(f"  {len(rows)} submission(s) landed inside a match window:")
    for (sid, uid, pid, track, sub_at, mid, status, q, st, fin) in rows:
        print(f"    sub {sid} user {uid} {track} at {sub_at}")
        print(f"      match {mid} {status}: queued {q} started {st} "
              f"finished {fin}")

print()
print("=" * 76)
print("WHICH SUBMISSIONS ARE REFERENCED BY WHICH RECORD STATES?")
print("=" * 76)
q = """
SELECT r.state, COUNT(DISTINCT v.submission_a) + COUNT(DISTINCT v.submission_b)
  FROM versus_records v JOIN records r ON r.id = v.record_id
 GROUP BY r.state
"""
for state, n in conn.execute(q):
    print(f"  {state:14} {n:6} submission references")

print()
print("=" * 76)
print("CONCLUSION")
print("=" * 76)
print("""
  If the guard holds and no in-flight records exist, then at the moment a
  submission is superseded, every record naming it is `finished`.

  That means "keep only the latest data.bin" can never break a match in
  flight -- there is no match in flight when a resubmission is allowed.

  What it CAN break: replaying a finished game whose submission blob is
  gone. That is a viewer/debug concern, not a live-play one.
""")
conn.close()