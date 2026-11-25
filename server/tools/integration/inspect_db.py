import json
import sqlite3
import sys

conn = sqlite3.connect(sys.argv[1])
print("=== verdict / reason ===")
for row in conn.execute("SELECT verdict, reason, COUNT(*) FROM versus_records "
                        "GROUP BY 1,2 ORDER BY 3 DESC"):
    print("  ", row)

print("=== violation details ===")
for record_id, reason, raw in conn.execute(
        "SELECT record_id, reason, outcome FROM versus_records "
        "WHERE verdict LIKE '%violation%'"):
    outcome = json.loads(raw)
    data = outcome.get("data", {})
    print(f"  record {record_id}  reason={reason}")
    print(f"    compileFailed={data.get('compileFailed')}  "
          f"deathStatus={data.get('deathStatus')}")
    print(f"    detail={data.get('detail')}")
    for side, facts in (outcome.get("players") or {}).items():
        status = facts.get("status")
        code = facts.get("exitCode")
        stderr = (facts.get("stderrTail") or "")[:400]
        print(f"    {side}: status={status} exit={code}")
        if stderr.strip():
            print(f"       stderr: {stderr.strip()[:300]}")