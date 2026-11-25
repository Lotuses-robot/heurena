#!/bin/bash
# Why does collect2 say "cannot find 'ld'" when /usr is mounted?
#
# Candidates:
#   a. /usr/bin/ld is not actually visible in the box
#   b. it is visible but not executable
#   c. it is fine, but PATH inside the sandbox does not contain /usr/bin
#      (collect2 --print-prog-name=ld returned bare "ld", so it uses PATH)
#   d. the symlink target /usr/bin/x86_64-linux-gnu-ld is missing
set -u

BOX=62
isolate --box-id=$BOX --cleanup 2>/dev/null
ROOT=$(isolate --box-id=$BOX --cg --init 2>/dev/null)
BOXDIR="$ROOT/box"

run() { isolate --box-id=$BOX --cg --run "$@" 2>&1; }

echo "=== (c) what is PATH inside the box? ==="
run --processes=8 -- /usr/bin/env | head -12

echo
echo "=== (a) is /usr/bin/ld visible? ==="
run --processes=8 -- /bin/ls -la /usr/bin/ld 2>&1 | head -3

echo
echo "=== (d) is the symlink target there? ==="
run --processes=8 -- /bin/ls -la /usr/bin/x86_64-linux-gnu-ld 2>&1 | head -3

echo
echo "=== (b) can it run? ==="
run --processes=8 -- /usr/bin/ld --version 2>&1 | head -3

echo
echo "=== does g++ work if PATH is provided? ==="
cat > "$BOXDIR/h.cpp" <<'CPP'
#include <cstdio>
int main(){ printf("hello\n"); }
CPP
cd "$BOXDIR" || exit 1
echo "--- with -E PATH ---"
isolate --box-id=$BOX --cg --run --cg-mem=4194304 --processes=128 --time=120 \
    -E PATH '--dir=box=./box:rw' \
    -- /usr/bin/g++ -O2 -std=c++17 h.cpp -o prog 2>&1 | head -4
echo "  prog: $(test -f ./prog && echo YES || echo no)"

isolate --box-id=$BOX --cleanup 2>/dev/null