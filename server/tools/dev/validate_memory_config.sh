#!/bin/bash
# Validate a per-player / totalMemoryMb configuration against the real sandbox.
#
# Effects both packs, because a per-player limit is global: raising it to 512
# means every pack's totalMemoryMb must cover two of them plus the judge.
#
#   ./validate_memory_config.sh <per-player-MB> <total-MB> [load...]
#
# Files are backed up and restored on exit, including on Ctrl-C.
set -u

REPO=/mnt/d/Fatalis/Projects/Heurena/server
SANDBOX=/mnt/d/Fatalis/Projects/heurena-execution/heurena-sandbox/src/heurena_sandbox
LANG_FILE="$SANDBOX/languages.py"
META_GOMOKU="$REPO/problems/gomoku/meta.json"
META_REVERSE="$REPO/problems/gomoku-reverse/meta.json"

LANG_BACKUP=$(mktemp)
GOMOKU_BACKUP=$(mktemp)
REVERSE_BACKUP=$(mktemp)
cp "$LANG_FILE" "$LANG_BACKUP"
cp "$META_GOMOKU" "$GOMOKU_BACKUP"
cp "$META_REVERSE" "$REVERSE_BACKUP"

cleanup() {
    cp "$LANG_BACKUP" "$LANG_FILE"
    cp "$GOMOKU_BACKUP" "$META_GOMOKU"
    cp "$REVERSE_BACKUP" "$META_REVERSE"
    echo "(restored languages.py and both meta.json)"
}
trap cleanup EXIT

PER=${1:?usage: validate_memory_config.sh PER_MB TOTAL_MB [LOAD...]}
TOTAL=${2:?usage: validate_memory_config.sh PER_MB TOTAL_MB [LOAD...]}

sed -i "s/max(base.get(\"memMb\", 0), [0-9]*)/max(base.get(\"memMb\", 0), $PER)/g" "$LANG_FILE"
sed -i "s/\"totalMemoryMb\": [0-9]*/\"totalMemoryMb\": $TOTAL/" "$META_GOMOKU"
sed -i "s/\"totalMemoryMb\": [0-9]*/\"totalMemoryMb\": $TOTAL/" "$META_REVERSE"

echo "config: per-player=$PER  both packs totalMemoryMb=$TOTAL"
echo

cd "$REPO" || exit 1
for ALLOC in "${@:3}"; do
    OUT=$(ALLOC_MB="$ALLOC" ./tools/integration/run_reverse_memory.sh 2>&1)
    N=$(printf '%s\n' "$OUT" | grep -c "reported mem_killed")
    G=$(printf '%s\n' "$OUT" | grep "match row" | head -1)
    R=$(printf '%s\n' "$OUT" | grep "match row" | tail -1)
    echo "alloc=${ALLOC}MB  mem_killed=$N"
    echo "    gomoku : $G"
    echo "    reverse: $R"
done