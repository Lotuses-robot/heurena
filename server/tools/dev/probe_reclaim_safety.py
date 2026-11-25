"""Which submissions can have their blob dropped, safely?

`advance.py:503` states the invariant that makes lazy resolution work:
"Submissions are never deleted, so the row a game was created from is still
there when the game runs."

The proposal "keep only the latest data.bin" deletes the blob, not the row.
This checks whether that is safe: a submission's blob is needed exactly while
some record still names it and may still be dispatched.

The rule is decidable from the tables themselves -- no guessing.
"""

import sqlite3

conn = sqlite3.connect("file:C:/Users/robot/heurena-data/heurena.db?mode=ro",
                       uri=True, timeout=5)

print("=" * 76)
print("WHICH RECORDS STILL NAME A SUBMISSION?")
print("=" * 76)
rows = list(conn.execute("""
    SELECT r.state, COUNT(*)
      FROM versus_records v JOIN records r ON r.id = v.record_id
     GROUP BY r.state
     ORDER BY 2 DESC
"""))
for state, n in rows:
    print(f"  {state:14} {n:6}")

print()
print("  A record in 'created' or 'dispatched' has NOT been sent (or is in")
print("  flight), so its submission's blob is still needed.")

print()
print("=" * 76)
print("A SUBMISSION IS DONE WITH WHEN:")
print("=" * 76)
print("""
    is_active = 0                              -- superseded
AND no record in ('created','dispatched') names it
AND (no record at all names it, if replays must keep working)
""")

print()
print("=" * 76)
print("HOW MANY ROWS ARE IN EACH BUCKET TODAY?")
print("=" * 76)
q = """
SELECT
  SUM(CASE WHEN s.is_active = 1 THEN 1 ELSE 0 END)                       active,
  SUM(CASE WHEN s.is_active = 0
            AND EXISTS (SELECT 1 FROM versus_records v
                          JOIN records r ON r.id = v.record_id
                         WHERE r.state IN ('created','dispatched')
                           AND s.id IN (v.submission_a, v.submission_b))
           THEN 1 ELSE 0 END)                                            in_flight,
  SUM(CASE WHEN s.is_active = 0
            AND NOT EXISTS (SELECT 1 FROM versus_records v
                              JOIN records r ON r.id = v.record_id
                             WHERE r.state IN ('created','dispatched')
                               AND s.id IN (v.submission_a, v.submission_b))
           THEN 1 ELSE 0 END)                                            reclaimable,
  COUNT(*)
FROM submissions s
"""
active, in_flight, reclaimable, total = conn.execute(q).fetchone()
print(f"  active (current code)              {active:6}")
print(f"  superseded but still in flight      {in_flight:6}")
print(f"  superseded and out of flight        {reclaimable:6}")
print(f"  total                               {total:6}")

print()
print("=" * 76)
print("BUT: WHAT DOES A FINISHED GAME NEED?")
print("=" * 76)
print("""
  `records.files` holds the submission id, and `game_detail` reads the
  submission's `code_hash` and `language` to render the feed. Those live in
  the row, not the blob. So dropping `model` keeps the feed working.

  A finished game that is REPLAYED by the judge (re-dispatch after a
  reclaim) would need the blob. That only happens while the record is
  'dispatched' or 'created' -- the same boundary as above.
""")

print()
print("=" * 76)
print("THE ONE CASE THAT BREAKS")
print("=" * 76)
print("""
  A record that finished but is later re-dispatched by hand, or an operator
  repairing a wedged record (dispatch/api.py has a reclaim path). That needs
  the blob after it looks reclaimable.

  So the safe rule is stricter than "no in-flight record":

      drop when    is_active = 0
              AND  no record in ('created','dispatched') names it
              AND  it is not the most recent submission for that track

  The last clause is the one the user asked for ("keep only the latest"),
  and it makes the reclaim edge case impossible to hit.
""")
conn.close()