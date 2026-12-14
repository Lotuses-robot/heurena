#!/bin/sh
# Run the end-to-end loop against a real server.
#
# Builds a throwaway database, inserts the two invites and the sandbox token it
# is going to use, starts the server, runs tools/e2e.py, and stops the server.
#
#     ./tools/run_e2e.sh
#
# Everything is cleaned up afterwards. The database lives in a temp directory
# chosen here, so nothing the test does can touch a real one.

set -eu

REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PY="$REPO/.venv/bin/python"
PORT=8791

[ -x "$PY" ] || { echo "run ./install.sh first" >&2; exit 2; }

TMP=$(mktemp -d)
DB="$TMP/heurena.db"
PROBLEMS="$REPO/tests/fixtures"   # the fixture pack; problems/ holds real problems
LOG="$TMP/server.log"

INVITE_ALICE=$(python3 -c 'import secrets; print(secrets.token_hex(10))')
INVITE_BOB=$(python3 -c 'import secrets; print(secrets.token_hex(10))')
INVITE_EDGE=$(python3 -c 'import secrets; print(secrets.token_hex(10))')
SANDBOX_TOKEN=$(python3 -c 'import secrets; print(secrets.token_hex(32))')

cleanup() {
    if [ -n "${SERVER_PID:-}" ]; then
        kill "$SERVER_PID" 2>/dev/null || true
        wait "$SERVER_PID" 2>/dev/null || true
    fi
    rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

echo "preparing the database"
"$PY" - "$DB" "$INVITE_ALICE" "$INVITE_BOB" "$INVITE_EDGE" "$SANDBOX_TOKEN" <<'PY'
import sys

sys.path.insert(0, "src")
from heurena_server.api.app import ALL_SCHEMAS
from heurena_server.core import db
from heurena_server.core import accounts

db_path, invite_a, invite_b, invite_edge, sandbox_token = sys.argv[1:6]
conn = db.connect(db_path)
db.create_schema(conn, ALL_SCHEMAS)
now = "2026-11-19T10:00:00Z"
with db.transaction(conn) as cur:
    for code in (invite_a, invite_b, invite_edge):
        cur.execute("INSERT INTO invites (code, created_at) VALUES (?,?)", (code, now))
    cur.execute(
        "INSERT INTO sandboxes (token_hash, label, created_at) VALUES (?,?,?)",
        (accounts.hash_token(sandbox_token), "e2e", now),
    )
conn.close()
PY

echo "starting the server"
cd "$REPO"
PYTHONPATH="$REPO/src" "$PY" -m heurena_server \
    --db "$DB" --problems-dir "$PROBLEMS" \
    --host 127.0.0.1 --port "$PORT" \
    --log-level warning >"$LOG" 2>&1 &
SERVER_PID=$!

# A python health check rather than curl: curl honours proxy settings even
# for loopback, which made this loop hang silently.
health() {
    "$PY" - "$PORT" <<'PYHEALTH'
import sys, urllib.request
port = sys.argv[1]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(f"http://127.0.0.1:{port}/api/problem", timeout=2) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)
PYHEALTH
}

ready=no
for _ in $(seq 1 60); do
    if health; then ready=yes; break; fi
    sleep 0.25
done

if [ "$ready" != yes ]; then
    echo "server did not start; log follows" >&2
    cat "$LOG" >&2
    exit 1
fi

if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "server exited after starting; log follows" >&2
    cat "$LOG" >&2
    exit 1
fi

echo "running the loop"
cd "$REPO"
E2E_INVITE_ALICE="$INVITE_ALICE" \
E2E_INVITE_BOB="$INVITE_BOB" \
E2E_SANDBOX_TOKEN="$SANDBOX_TOKEN" \
PYTHONPATH=src "$PY" tools/e2e.py

echo
echo "running edge cases"
E2E_BASE="http://127.0.0.1:$PORT" \
E2E_INVITE="$INVITE_EDGE" \
E2E_SANDBOX_TOKEN="$SANDBOX_TOKEN" \
"$PY" tools/edges.py

echo
echo "server log (last 20 lines):"
tail -20 "$LOG"