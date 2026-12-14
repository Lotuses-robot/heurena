#!/bin/sh
# Install heurena-server.
#
#     ./install.sh          create .venv with uv and install dependencies
#
# Unlike unisolate and heurena-sandbox, this one needs third-party packages
# (fastapi, uvicorn), so it creates a virtualenv instead of copying source into
# the system site directory.
#
# No 9p check: the server reads small files per request and has no hot path that
# would notice /mnt. The database file, however, must not live on /mnt, and
# __main__.py refuses to start if it does.

set -eu

REPO=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
VENV="$REPO/.venv"
PYTHON=${PYTHON:-3.13}

say() { printf '%s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

say "heurena-server installer"
say "========================"

command -v uv >/dev/null 2>&1 || die "uv not found (https://docs.astral.sh/uv/)"

[ -f "$REPO/src/heurena_server/__init__.py" ] \
    || die "does not look like the server repo: $REPO/src/heurena_server missing"

if [ ! -x "$VENV/bin/python" ]; then
    say "creating $VENV (python $PYTHON)"
    uv venv --python "$PYTHON" "$VENV"
fi

say "installing dependencies"
uv pip install --quiet --python "$VENV/bin/python" -r "$REPO/requirements.txt"

say ""
say "done. run it with:"
say "    PYTHONPATH=src $VENV/bin/python -m heurena_server --db heurena.db --problems-dir ./problems"