#!/bin/bash
# --check-pack on both real packs. Wrapped in a file because this shell keeps
# eating `$p` in a `for` loop typed inline.
set -u
cd /mnt/d/Fatalis/Projects/Heurena/server || exit 1
for p in gomoku gomoku-reverse; do
    echo "=== $p ==="
    PYTHONPATH=src .venv/bin/python -m heurena_server --check-pack "problems/$p" 2>&1 | tail -14
    echo
done