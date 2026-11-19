#!/bin/sh
# Install heurena-server.
#
#     ./install.sh          install into .venv and link bin/heurena-server
#
# Unlike unisolate and heurena-sandbox, this one needs third-party packages
# (fastapi, uvicorn), so it creates a virtualenv instead of copying source into
# the system site directory. The system Python here is EXTERNALLY-MANAGED
# (PEP 668) and pip is not installed, so a venv is also the path of least
# resistance.
#
# No 9p check: the server reads small files per request and has no hot path that
# would notice /mnt. The database file, however, must not live on /mnt, and
# __main__.py refuses to start if it does.

set -eu

REPO=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
VENV="$REPO/.venv"
PYTHON=${PYTHON:-python3}

say() { printf '%s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

say "heurena-server installer"
say "========================"

command -v "$PYTHON" >/dev/null 2>&1 || die "$PYTHON not found"
"$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' \
    || die "$PYTHON is $("$PYTHON" -V 2>&1); needs 3.10 or newer"

[ -f "$REPO/src/heurena_server/__init__.py" ] \
    || die "does not look like the server repo: $REPO/src/heurena_server missing"

if [ ! -x "$VENV/bin/python" ]; then
    say "creating $VENV"
    "$PYTHON" -m venv "$VENV"
fi

say "installing dependencies"
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet -r "$REPO/requirements.txt"

say ""
say "done. run it with:"
say "    $REPO/bin/heurena-server --db /var/lib/heurena/heurena.db --problems-dir ./problems"
