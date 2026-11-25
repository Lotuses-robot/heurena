#!/bin/bash
# What primitives does isolate actually give us?
#
# Before designing an architecture around isolate, measure the things a
# design would rest on:
#   1. --meta: what does it report, and is it enough to replace our facts?
#   2. one box, two concurrent --run: allowed or serialized?
#   3. box lifecycle: what survives --run, what --cleanup removes?
#   4. can g++ actually build inside a box at all?
set -u

BOX=61
isolate --box-id=$BOX --cleanup 2>/dev/null

echo "=============================================================="
echo "1. --meta: the structured result"
echo "=============================================================="
ROOT=$(isolate --box-id=$BOX --cg --init 2>/dev/null)
echo "box root: $ROOT"
META=/tmp/iso_meta_$BOX.txt
rm -f "$META"
isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=4 --time=2 \
    --meta="$META" -- /usr/bin/python3 -c 'print("hi")' 2>&1 | head -3
echo "--- meta file ---"
cat "$META" 2>/dev/null || echo "(no meta file written)"

echo
echo "=============================================================="
echo "2. One box, two concurrent --run"
echo "=============================================================="
B="$ROOT/box"
cat > "$B/slow.py" <<'PY'
import time, sys
print("start", sys.argv[1] if len(sys.argv) > 1 else "", flush=True)
time.sleep(2)
print("done", flush=True)
PY
echo "--- first run in background, second run immediately after ---"
( isolate --box-id=$BOX --cg --run --time=10 -- /usr/bin/python3 slow.py A 2>&1 | sed 's/^/  [A] /' ) &
FIRST=$!
sleep 0.4
( isolate --box-id=$BOX --cg --run --time=10 -- /usr/bin/python3 slow.py B 2>&1 | sed 's/^/  [B] /' ) &
SECOND=$!
wait $FIRST $SECOND
echo "  (if B waited for A, the two lines are sequential)"

echo
echo "=============================================================="
echo "3. What survives one --run"
echo "=============================================================="
isolate --box-id=$BOX --cg --run -- /bin/sh -c 'echo created > ./survivor; echo sub > /dev/null; mkdir -p subdir; echo x > subdir/f' 2>&1 | head -2
echo "--- box contents ---"
ls -la "$B" 2>/dev/null | head -8

echo
echo "=============================================================="
echo "4. g++ inside the box, with candidate dir rules"
echo "=============================================================="
cat > "$B/hello.cpp" <<'CPP'
#include <cstdio>
int main() { printf("hello\n"); return 0; }
CPP
cd "$B" || exit 1
echo "--- attempt: default dirs only ---"
isolate --box-id=$BOX --cg --run --cg-mem=4194304 --processes=128 --time=120 \
    "--dir=box=./box:rw" -- /usr/bin/g++ -O2 -std=c++17 hello.cpp -o prog 2>&1 | head -4
echo
echo "--- attempt: explicit /usr /lib /lib64 /etc ---"
isolate --box-id=$BOX --cg --run --cg-mem=4194304 --processes=128 --time=120 \
    "--dir=box=./box:rw" --dir=/usr --dir=/lib --dir=/lib64 --dir=/etc \
    -- /usr/bin/g++ -O2 -std=c++17 hello.cpp -o prog 2>&1 | head -4
echo "  prog exists: $(test -f ./prog && echo yes || echo no)"

isolate --box-id=$BOX --cleanup 2>/dev/null
echo
echo "(done)"