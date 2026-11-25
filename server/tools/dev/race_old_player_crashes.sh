#!/bin/bash
# The other half, done correctly this time.
#
# First attempt ran the OLD engine against the MIGRATED packs. Those packs call
# `box.spawn("a")`, which the old driver refuses, so every run hit the 90 s
# timeout and produced no verdict at all -- 20 useless samples.
#
# The old engine needs the packs from before commit 1d788aa. Extracted here
# from git so the repository's working tree is not touched.
set -u

BASE=/opt/e-verify/baseline
LEGACY=/opt/e-verify/legacy-packs

if [ ! -d "$BASE" ]; then
    echo "baseline not staged"
    exit 1
fi

rm -rf "$LEGACY"
cp -a /tmp/legacy-packs/server/problems "$LEGACY"
chmod -R a+rX "$LEGACY"

cd "$BASE/heurena-sandbox" || exit 1

for i in $(seq 1 10); do
    env PYTHONPATH="$BASE/heurena-sandbox/src" \
        timeout 120 python3 tests/e2e/run_e2e.py \
        --pack "$LEGACY/gomoku" --only player-crashes 2>&1 \
        | grep -E "^  (ok|FAIL) " \
        | sed "s/^/old run $i: /"
done

echo
echo "(done)"