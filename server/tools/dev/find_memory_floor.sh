#!/bin/bash
# Find the smallest per-player memMb that lets two C++ players build and play
# on gomoku-reverse. Run inside WSL as root.
set -u

REPO=/mnt/d/Fatalis/Projects/Heurena/server
SANDBOX=/mnt/d/Fatalis/Projects/heurena-execution/heurena-sandbox/src/heurena_sandbox
LANG_FILE="$SANDBOX/languages.py"
BACKUP=$(mktemp)
cp "$LANG_FILE" "$BACKUP"

cleanup() {
    cp "$BACKUP" "$LANG_FILE"
    echo "(restored $LANG_FILE)"
}
trap cleanup EXIT

cd "$REPO" || exit 1

for PER in 256 320 384 448 512; do
    sed -i "s/max(base.get(\"memMb\", 0), [0-9]*)/max(base.get(\"memMb\", 0), $PER)/g" "$LANG_FILE"

    OUT=$(ALLOC_MB=0 ./tools/integration/run_reverse_memory.sh 2>&1)
    N=$(printf '%s\n' "$OUT" | grep -c "reported mem_killed")
    R=$(printf '%s\n' "$OUT" | grep "match row" | tail -1)

    echo "per-player=$PER  mem_killed=$N  $R"
done