#!/bin/bash
# Two loose ends, both decisive for the architecture.
#
# 1. My previous test was wrong: I ran "./imports.py" without a shebang, so
#    "Permission denied" was execve failing on the file, not --processes=1
#    blocking anything. Redo it properly, and also test a player that
#    actually tries to fork, to see which errno it gets.
#
# 2. memory.peak accepted a write but did not change. Confirm that carefully
#    in a cgroup we create ourselves, so there is no doubt about which
#    cgroup was being written to.
set -u

BOX=905
ISO="isolate --box-id=$BOX --cg"
$ISO --cleanup 2>/dev/null
ROOT=$($ISO --init) || { echo "init failed"; exit 1; }
B="$ROOT/box"; cd "$B" || exit 1

echo "=== 1a. Python under --processes=1 ==="
cat > imports.py <<'PY'
import json, re, math, collections, itertools, heapq, random, datetime, sys
print("stdlib imports ok", flush=True)
print("cpu_count", flush=True)
PY
$ISO --run --cg-mem=524288 --processes=1 --time=30 --silent \
    -- /usr/bin/python3 ./imports.py 2>&1 | head -4

echo
echo "=== 1b. does numpy import under --processes=1? ==="
cat > np.py <<'PY'
try:
    import numpy
    print("numpy ok", numpy.__version__, flush=True)
except Exception as e:
    print("numpy failed:", type(e).__name__, e, flush=True)
PY
$ISO --run --cg-mem=524288 --processes=1 --time=30 --silent \
    -- /usr/bin/python3 ./np.py 2>&1 | head -4

echo
echo "=== 1c. a player that tries to fork -- what errno? ==="
cat > forker.py <<'PY'
import os, sys
try:
    pid = os.fork()
    print("fork ok", flush=True)
except OSError as e:
    print("fork denied:", e.errno, e.strerror, flush=True)
PY
$ISO --run --cg-mem=524288 --processes=1 --time=30 --silent \
    -- /usr/bin/python3 ./forker.py 2>&1 | head -3

echo
echo "=== 2. memory.peak reset, in a cgroup we own ==="
CG=/sys/fs/cgroup/iso905probe
mkdir -p "$CG" 2>/dev/null || { echo "  cannot create cgroup (not delegated) -- skipping"; CG=""; }
if [ -n "$CG" ]; then
    echo "  fresh cgroup, peak = $(cat "$CG/memory.peak" 2>/dev/null)"
    # push it up with a real allocation in a child of this cgroup
    ( echo $$ > "$CG/cgroup.procs" 2>/dev/null && \
      python3 -c "
b = bytearray(80 << 20)
for i in range(0, len(b), 4096): b[i] = 1
" ) 2>/dev/null
    echo "  after 80MB alloc, peak = $(cat "$CG/memory.peak" 2>/dev/null)"
    echo 0 > "$CG/memory.peak" 2>&1 && echo "  write 0 -> rc=0" || echo "  write 0 -> rc=$?"
    echo "  after write 0, peak = $(cat "$CG/memory.peak" 2>/dev/null)"
    echo 1 > "$CG/memory.peak" 2>&1 && echo "  write 1 -> rc=0" || echo "  write 1 -> rc=$?"
    echo "  after write 1, peak = $(cat "$CG/memory.peak" 2>/dev/null)"
    rmdir "$CG" 2>/dev/null
fi

echo
echo "=== 2b. and via the box cgroup isolate made ==="
$ISO --run --cg-mem=524288 --processes=4 --time=30 --silent \
    -- /usr/bin/python3 -c "
b = bytearray(80 << 20)
for i in range(0, len(b), 4096): b[i] = 1
" >/dev/null 2>&1
BCG=/sys/fs/cgroup/isolate.slice/isolate.service/box-$BOX
if [ -d "$BCG" ]; then
    echo "  box peak before reset : $(cat "$BCG/memory.peak" 2>/dev/null)"
    echo 0 > "$BCG/memory.peak" 2>&1 && echo "  write 0 -> rc=0" || echo "  write 0 -> rc=$?"
    echo "  box peak after reset  : $(cat "$BCG/memory.peak" 2>/dev/null)"
else
    echo "  box cgroup not found at $BCG"
fi

$ISO --cleanup 2>/dev/null
echo
echo "(done)"