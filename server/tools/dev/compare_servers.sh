#!/bin/bash
# Does the NEW server read the migrated packs where the old one 500s?
#
# The old server (8081, started 12:21) predates the pack migration and fails
# with "meta.json is missing totalMemoryMb". This asks the same question of the
# new build on 8099, with the same token, so the comparison is one variable.
set -u

TOKEN=$(cat /etc/heurena/sandbox.token)

for PORT in 8081 8099; do
    echo "=== port $PORT: GET /api/sandbox/work ==="
    curl -s -m 15 -w '\nHTTP %{http_code}\n' \
        -H "Authorization: Bearer ${TOKEN}" \
        "http://127.0.0.1:${PORT}/api/sandbox/work" 2>&1 | tail -2
    echo
done

echo "=== port 8099: can it load both packs ==="
curl -s -m 5 "http://127.0.0.1:8099/api/problem" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print([p["id"] for p in d["items"]])'