#!/bin/sh
# Run the e2e loop repeatedly and stop at the first ConnectionReset,
# printing the traceback that precedes it.
cd /mnt/d/Fatalis/Projects/Heurena/server || exit 1
i=1
while [ "$i" -le 8 ]; do
    out=$(./tools/run_e2e.sh 2>&1)
    if echo "$out" | grep -q ConnectionReset; then
        echo "=== failed on run $i ==="
        echo "$out" | grep -B 40 ConnectionReset | head -60
        exit 1
    fi
    echo "run $i ok"
    i=$((i + 1))
done
