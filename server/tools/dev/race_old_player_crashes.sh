#!/bin/bash
# The other half: is the OLD implementation's `unresponsive` deterministic?
#
# The new driver gives `crashed` 20/20. If the old one gives `unresponsive`
# 20/20 as well, this is a plain behaviour change between two deterministic
# implementations -- not a race -- and the baseline is simply stale. If the
# old one mixes, then `unresponsive` was one sample of a race and recording
# it as "the" baseline was the mistake.
set -u

BASE=/opt/e-verify/baseline
PACKS=/opt/e-verify/heurena/server/problems

if [ ! -d "$BASE" ]; then
    echo "baseline not staged; copying"
    rm -rf "$BASE"
    cp -a /mnt/d/Fatalis/Projects/heurena-execution-baseline "$BASE"
    chown -R heurena:heurena "$BASE"
fi

cd "$BASE/heurena-sandbox" || exit 1

for i in $(seq 1 20); do
    env PYTHONPATH="$BASE/heurena-sandbox/src" \
        timeout 180 python3 tests/e2e/run_e2e.py \
        --pack "$PACKS/gomoku" --only player-crashes 2>&1 \
        | grep -E "ok |FAIL " \
        | sed "s/^/old run $i: /"
done

echo
echo "(done)"