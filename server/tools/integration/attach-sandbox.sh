#!/bin/sh
# Point the local sandbox at a running server, for a cross-machine check.
#
#     ./tools/integration/attach-sandbox.sh http://192.168.1.107:8802
#
# Reads the token the server script printed (or the env.json it wrote), writes
# it to /etc/heurena/sandbox.token, and runs heurena-sandbox in the foreground.
# Interrupt to stop; the server keeps the match and re-dispatches later.
#
# Must run as root inside WSL: the sandbox needs cgroups and unisolate.

set -eu

URL=${1:-http://127.0.0.1:8801}
DATA_DIR=${2:-/tmp/heurena-integ}
TOKEN_FILE=/etc/heurena/sandbox.token

[ "$(id -u)" -eq 0 ] || { echo "must run as root" >&2; exit 2; }
[ -f "$DATA_DIR/env.json" ] || {
    echo "no env.json in $DATA_DIR -- start tools/integration/server.py first" >&2
    exit 2
}

python3 - "$DATA_DIR/env.json" "$TOKEN_FILE" <<'PY'
import json, sys, os

env = json.load(open(sys.argv[1]))
open(sys.argv[2], "w").write(env["token"] + "\n")
os.chmod(sys.argv[2], 0o600)
print("token written to", sys.argv[2])
PY

exec heurena-sandbox --server-url "$URL" --log-level info