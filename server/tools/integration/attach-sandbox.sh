#!/bin/sh
# Point the local sandbox at a running server.
#
#     ./tools/integration/attach-sandbox.sh http://127.0.0.1:8802
#
# Reads the token the server script printed (or the env.json it wrote), writes
# it to a token file, and runs heurena-sandbox in the foreground. Interrupt to
# stop; the server keeps the match and re-dispatches later.
#
# Runs on the sandbox host as an ordinary user in the `isolate` group;
# isolate is the only setuid component. Needs isolate installed.

set -eu

URL=${1:-http://127.0.0.1:8801}
DATA_DIR=${2:-/tmp/heurena-integ}
TOKEN_FILE=${HEURENA_TOKEN_FILE:-/etc/heurena/sandbox.token}
SANDBOX_SRC=${SANDBOX_SRC:-$(CDPATH= cd -- "$(dirname -- "$0")/../../../../heurena-sandbox/src" && pwd)}

[ -f "$DATA_DIR/env.json" ] || {
    echo "no env.json in $DATA_DIR -- start tools/integration/server.py first" >&2
    exit 2
}

python3 - "$DATA_DIR/env.json" "$TOKEN_FILE" <<'PY'
import json, sys, os

env = json.load(open(sys.argv[1]))
os.makedirs(os.path.dirname(sys.argv[2]) or ".", exist_ok=True)
open(sys.argv[2], "w").write(env["token"] + "\n")
os.chmod(sys.argv[2], 0o600)
print("token written to", sys.argv[2])
PY

exec env PYTHONPATH="$SANDBOX_SRC" python3 -m heurena_sandbox \
    --server-url "$URL" --token-file "$TOKEN_FILE" --log-level info