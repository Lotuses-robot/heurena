#!/bin/bash
# Does compile-then-run in ONE box work, or does the compile phase poison
# the run phase's memory accounting?
#
# The practices report claims two things that pull in opposite directions:
#   a. CMS compiles and runs in the same box (one --init, two --run)
#   b. cg-mem is the cgroup's lifetime peak and never resets (issue #197)
#
# If (b) is true and Heurena charges players by measured memory, (a) is
# unusable. If memory is only a hard limit, (a) is fine. So measure both
# halves separately:
#
#   1. is memory.max rewritten per --run?  (the hard limit)
#   2. does cg-mem accumulate across --run? (the reported number)
set -u

BOX=901
ISO="isolate --box-id=$BOX --cg"
$ISO --cleanup 2>/dev/null
ROOT=$($ISO --init) || { echo "init failed"; exit 1; }
B="$ROOT/box"

echo "=== 0. who can execute isolate ==="
stat -c '%a %U:%G  %n' /usr/bin/isolate
getent group isolate || echo "  (no isolate group!)"
echo "  current user: $(id -un) uid=$(id -u) groups=$(id -Gn)"

# Allocate N MiB, touch every page, print what it managed.
cat > "$B/hog.py" <<'PY'
import sys
mb = int(sys.argv[1])
print("allocating %d MB" % mb, flush=True)
try:
    b = bytearray(mb << 20)
    for i in range(0, len(b), 4096):
        b[i] = 1
    print("allocated ok", flush=True)
except MemoryError:
    print("MemoryError", flush=True)
PY

mem() { grep '^cg-mem:' "$1" 2>/dev/null | cut -d: -f2; }

run() {  # run <label> <cg-mem-KB> <alloc-MB>
    local label=$1 kb=$2 mb=$3
    local meta="/tmp/iso901_$label.meta"
    rm -f "$meta"
    $ISO --run --cg-mem="$kb" --processes=4 --time=30 --meta="$meta" \
        -- /usr/bin/python3 ./hog.py "$mb" >/dev/null 2>&1
    echo "  $label: alloc=${mb}MB limit=$((kb/1024))MB -> cg-mem=$(mem "$meta") KB"
}

echo
echo "=== 1. three runs in one box: does the reported peak reset? ==="
cd "$B" || exit 1
run "a_200mb" 2097152 200     # 2 GiB limit, allocates 200 MB
run "b_10mb"  2097152 10      # 2 GiB limit, allocates only 10 MB
echo "  ^ if b_10mb ~= a_200mb, cg-mem does NOT reset between runs"

echo
echo "=== 2. is memory.max rewritten per run? (the hard limit) ==="
meta=/tmp/iso901_c.meta; rm -f "$meta"
$ISO --run --cg-mem=65536 --processes=4 --time=30 --meta="$meta" \
    -- /usr/bin/python3 ./hog.py 200 >/dev/null 2>&1
echo "  c_200mb_under_64MB_limit: exit=$?  $(grep -E '^(status|exitcode|cg-oom-killed|cg-mem):' "$meta" 2>/dev/null | tr '\n' ' ')"
echo "  ^ if this OOMs, the hard limit IS per-run and a shared box is safe for enforcement"

echo
echo "=== 3. compiling in the same box, then running ==="
cat > "$B/tiny.cpp" <<'CPP'
#include <cstdio>
int main() { printf("run phase alive\n"); return 0; }
CPP
meta_c=/tmp/iso901_compile.meta; rm -f "$meta_c"
$ISO --run --cg-mem=2097152 --processes=64 --time=60 --meta="$meta_c" \
    -E PATH=/usr/bin:/bin -- /usr/bin/g++ -O2 -std=c++17 tiny.cpp -o prog >/dev/null 2>&1
echo "  compile exit=$?  cg-mem=$(mem "$meta_c") KB  prog=$(test -f ./prog && echo YES || echo no)"
meta_r=/tmp/iso901_run.meta; rm -f "$meta_r"
$ISO --run --cg-mem=524288 --processes=1 --time=10 --meta="$meta_r" '--dir=box=' "--dir=box=$B" \
    -- ./prog 2>&1 | head -2
echo "  run cg-mem=$(mem "$meta_r") KB   (compile peak was $(mem "$meta_c") KB)"

$ISO --cleanup 2>/dev/null
for f in /tmp/iso901_*.meta; do rm -f "$f"; done
echo
echo "(done)"