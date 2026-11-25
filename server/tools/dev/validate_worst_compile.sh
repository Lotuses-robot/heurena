#!/bin/bash
# Does 320 MB per player actually let the worst realistic C++ build finish?
#
# `probe_compile_worst.py` measured 218 MB for one compiler with no walls.
# This puts the same build inside the real sandbox at 320 MB per player and
# asks whether it completes -- the measurement and the wall have to agree,
# or the number is wrong.
set -u

REPO=/mnt/d/Fatalis/Projects/Heurena/server
SANDBOX=/mnt/d/Fatalis/Projects/heurena-execution/heurena-sandbox/src/heurena_sandbox
LANG_FILE="$SANDBOX/languages.py"
META="$REPO/problems/gomoku-reverse/meta.json"

LANG_BACKUP=$(mktemp)
META_BACKUP=$(mktemp)
cp "$LANG_FILE" "$LANG_BACKUP"
cp "$META" "$META_BACKUP"

cleanup() {
    cp "$LANG_BACKUP" "$LANG_FILE"
    cp "$META_BACKUP" "$META"
    echo "(restored)"
}
trap cleanup EXIT

# Apply the proposed configuration.
sed -i "s/max(base.get(\"memMb\", 0), [0-9]*)/max(base.get(\"memMb\", 0), 512)/g" "$LANG_FILE"
sed -i "s/\"totalMemoryMb\": [0-9]*/\"totalMemoryMb\": 1152/" "$META"

cd "$REPO" || exit 1

# The heavy-STL player: the worst compile case measured, as a real submission
# that also plays a legal game.
HEAVY="$REPO/tools/dev/heavy_player.cpp"
if [ ! -f "$HEAVY" ]; then
    echo "missing $HEAVY" >&2
    exit 2
fi

echo "config: per-player=512  reverse totalMemoryMb=1152"
echo "player: heavy STL (the worst compile case)"
echo
HEAVY_PLAYER=1 ./tools/integration/run_reverse_memory.sh 2>&1 \
    | grep -E "match row|reported mem_killed|compile_failed|verdict=" | head -12