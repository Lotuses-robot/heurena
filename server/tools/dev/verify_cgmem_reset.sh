#!/bin/bash
# cg-mem is a lifetime high-water mark per box and never resets. Can we get a
# clean per-run number without giving up the single-box flow?
#
# Three candidates, test all:
#   A. reset memory.peak by writing to it  (issue #197 proposes this; unimplemented)
#   B. fresh box per phase, copy the artifact across
#   C. accept the pollution (only viable if nothing charges by memory)
#
# Also settles a loose end from the spike: does Python itself survive
# --processes=1? The interpreter is not supposed to fork, but imports can.
set -u

BOX=902
ISO="isolate --box-id=$BOX --cg"

echo "=== 1. does Python run under --processes=1? ==="
$ISO --cleanup 2>/dev/null
ROOT=$($ISO --init) || { echo "init failed"; exit 1; }
B="$ROOT/box"; cd "$B" || exit 1

cat > imports.py <<'PY'
import json, re, math, collections, itertools, heapq, random, datetime
print("stdlib imports ok", flush=True)
try:
    import numpy
    print("numpy ok", flush=True)
except ImportError:
    print("numpy absent (fine)", flush=True)
PY
$ISO --run --cg-mem=524288 --processes=1 --time=30 --silent -- ./imports.py 2>&1 | head -4
echo "  ^ 'ok' means a Python player survives --processes=1"

echo
echo "=== 2. can memory.peak be reset by writing to it? ==="
CG=$(find /run/isolate/cgroup /sys/fs/cgroup -maxdepth 3 -name "box-$BOX" -type d 2>/dev/null | head -1)
echo "  cgroup dir: ${CG:-<not found>}"
if [ -n "$CG" ]; then
    echo "  memory.peak before : $(cat "$CG/memory.peak" 2>/dev/null)"
    echo 0 > "$CG/memory.peak" 2>/dev/null \
        && echo "  write 0           : ACCEPTED" \
        || echo "  write 0           : REJECTED (read-only or unsupported)"
    echo "  memory.peak after  : $(cat "$CG/memory.peak" 2>/dev/null)"
fi

echo
echo "=== 3. fresh box per phase, artifact copied across ==="
cat > big.cpp <<'CPP'
#include <cstdio>
int main() {
    // touch ~200 MB so the compile peak and the run peak differ sharply
    char *p = new char[200u << 20];
    for (unsigned i = 0; i < (200u << 20); i += 4096) p[i] = 1;
    printf("run used ~200 MB\n");
    return 0;
}
CPP

CBOX=903
CISO="isolate --box-id=$CBOX --cg"
$CISO --cleanup 2>/dev/null
CROOT=$($CISO --init) || { echo "compile init failed"; exit 1; }
CB="$CROOT/box"
cp big.cpp "$CB/"
MC=/tmp/iso902_compile.meta; rm -f "$MC"
( cd "$CB" && $CISO --run --cg-mem=2097152 --processes=64 --time=120 --silent \
    --meta="$MC" -E PATH=/usr/bin:/bin -- /usr/bin/g++ -O2 big.cpp -o big ) >/dev/null 2>&1
echo "  compile cg-mem: $(grep '^cg-mem:' "$MC" 2>/dev/null | cut -d: -f2) KB"

# fresh run box, take only the binary
RBOX=904
RISO="isolate --box-id=$RBOX --cg"
$RISO --cleanup 2>/dev/null
RROOT=$($RISO --init) || { echo "run init failed"; exit 1; }
RB="$RROOT/box"
cp "$CB/big" "$RB/big"
chown -R "$(stat -c %u "$RB"):$(stat -c %g "$RB")" "$RB/big" 2>/dev/null
MR=/tmp/iso902_run.meta; rm -f "$MR"
( cd "$RB" && $RISO --run --cg-mem=524288 --processes=1 --time=30 --silent \
    --meta="$MR" '--dir=box=' "--dir=box=$RB" -- ./big ) 2>&1 | head -2
echo "  run cg-mem in fresh box: $(grep '^cg-mem:' "$MR" 2>/dev/null | cut -d: -f2) KB"
echo "  ^ ~204800 means clean; ~compile-peak means polluted"

for b in $BOX $CBOX $RBOX; do isolate --box-id=$b --cg --cleanup 2>/dev/null; done
rm -f /tmp/iso902_*.meta
echo
echo "(done)"