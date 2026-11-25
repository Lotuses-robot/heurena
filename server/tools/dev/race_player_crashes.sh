#!/bin/bash
# Is `player-crashes`'s reason deterministic?
#
# The baseline says `unresponsive`, the new driver says `crashed`. Before
# changing either, measure: if the same code produces different reasons run
# to run, then the baseline recorded one sample of a race and no value is
# "the" answer. If it is stable, the change is a real behaviour change and
# deserves its own decision.
set -u

EXEC=/opt/e-verify/execution
PACKS=/opt/e-verify/heurena/server/problems

cd "$EXEC/heurena-sandbox" || exit 1

for i in $(seq 1 20); do
    sudo -u heurena env PYTHONPATH="$EXEC/heurena-sandbox/src" \
        timeout 120 python3 tests/e2e/acceptance_isolate.py \
        --pack-root "$PACKS" --scratch-root /tmp/race-$i \
        --only player-crashes --packs gomoku 2>&1 \
        | grep -E "PASS|REGRESSION" \
        | sed "s/^/run $i: /"
    rm -rf /tmp/race-$i
done

echo
echo "--- distribution ---"