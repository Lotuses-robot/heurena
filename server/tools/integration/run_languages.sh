#!/bin/sh
# One real C++-vs-Python match, entirely inside WSL.
#
# Server and sandbox both run here rather than the server on Windows, because
# Windows' firewall blocks the port and the database must not live on /mnt
# (9p makes SQLite locking unreliable). Running both sides in WSL is also
# closer to how this deploys.
#
#     ./tools/integration/run_languages.sh
#
# Everything is cleaned up: the database is under /tmp, the sandbox is killed
# on exit.

set -eu

REPO=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
PY="$REPO/.venv/bin/python"
SANDBOX_PY=/usr/local/lib/python3.12/dist-packages
PORT=8809
DATA=${HEURENA_LANG_DATA:-$(mktemp -d /tmp/heurena-lang.XXXXXX)}
mkdir -p "$DATA"

[ -x "$PY" ] || { echo "run ./install.sh in WSL first" >&2; exit 2; }

TOKEN=$("$PY" -c 'import secrets; print(secrets.token_hex(32))')
INVITES=$("$PY" - <<'PY'
import json, secrets
print(json.dumps({f"player{i}": "inv-" + secrets.token_hex(6) for i in range(5)}))
PY
)

cleanup() {
    [ -n "${SERVER_PID:-}" ] && kill "$SERVER_PID" 2>/dev/null || true
    [ -n "${SANDBOX_PID:-}" ] && kill "$SANDBOX_PID" 2>/dev/null || true
    # Kept for inspection; set KEEP=1 to skip the cleanup entirely.
    [ -n "${KEEP:-}" ] || rm -rf "$DATA"
}
trap cleanup EXIT INT TERM

echo "starting the server"
PYTHONPATH="$REPO/src" "$PY" -m heurena_server \
    --db "$DATA/heurena.db" \
    --problems-dir "$REPO/problems" \
    --host 127.0.0.1 --port "$PORT" \
    --log-level warning >"$DATA/server.log" 2>&1 &
SERVER_PID=$!

for _ in $(seq 1 60); do
    if "$PY" - "$PORT" <<'PYHEALTH' >/dev/null 2>&1
import sys, urllib.request
port = sys.argv[1]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(f"http://127.0.0.1:{port}/api/problem", timeout=2) as r:
    sys.exit(0 if r.status == 200 else 1)
PYHEALTH
    then break; fi
    sleep 0.25
done

echo "seeding invites and the sandbox token"
PYTHONPATH="$REPO/src" "$PY" - "$DATA/heurena.db" "$TOKEN" "$INVITES" <<'PY'
import json, sys
sys.path.insert(0, "src")
from heurena_server.core import accounts, db

db_path, token, invites = sys.argv[1:4]
conn = db.connect(db_path)
now = "2026-11-19T10:00:00Z"
with db.transaction(conn) as cur:
    for code in json.loads(invites).values():
        cur.execute("INSERT INTO invites (code, created_at) VALUES (?,?)", (code, now))
    cur.execute("INSERT INTO sandboxes (token_hash,label,created_at) VALUES (?,?,?)",
                (accounts.hash_token(token), "lang-e2e", now))
conn.close()
PY

echo "starting the sandbox"
PYTHONPATH="$SANDBOX_PY" "$PY" -m heurena_sandbox \
    --server-url "http://127.0.0.1:$PORT" \
    --token-file "$DATA/token" \
    --tmp-root "$DATA/tmp" \
    --lock-file "$DATA/sandbox.lock" \
    --log-level info >"$DATA/sandbox.log" 2>&1 &
SANDBOX_PID=$!

# The token file is written by the sandbox on first run; seed it before start
# so the same token the database knows is the one it uses.
sleep 1
echo "$TOKEN" > "$DATA/token"
chmod 600 "$DATA/token"
kill "$SANDBOX_PID" 2>/dev/null || true
wait "$SANDBOX_PID" 2>/dev/null || true

PYTHONPATH="$SANDBOX_PY" "$PY" -m heurena_sandbox \
    --server-url "http://127.0.0.1:$PORT" \
    --token-file "$DATA/token" \
    --tmp-root "$DATA/tmp" \
    --lock-file "$DATA/sandbox.lock" \
    --log-level info >>"$DATA/sandbox.log" 2>&1 &
SANDBOX_PID=$!

sleep 3

echo "running the driver"
PYTHONPATH="$REPO/src" "$PY" "$REPO/tools/integration/languages.py" \
    --base "http://127.0.0.1:$PORT" \
    --token "$TOKEN" \
    --invites "$INVITES"
STATUS=$?

echo
echo "--- server log (tail) ---"
tail -15 "$DATA/server.log"
echo "--- sandbox log (tail) ---"
tail -30 "$DATA/sandbox.log"
echo "--- verdicts by reason ---"
"$PY" - "$DATA/heurena.db" <<'PYDB'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
for row in conn.execute(
        "SELECT v.verdict, v.reason, COUNT(*) FROM versus_records v "
        "GROUP BY v.verdict, v.reason ORDER BY 3 DESC"):
    print("   ", row)
PYDB

exit $STATUS