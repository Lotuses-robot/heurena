#!/bin/bash
# Why is the box writable at run time when no `rw` was given?
#
# The default rule is `box=./box:rw` (rules.c:347). It is not "read-only by
# default" -- it is explicitly read-write by default, and the way to change
# it is to *override the default rule* rather than to add a rule.
#
# `--dir=box=` (empty right-hand side) deletes the default rule. Then a rule
# with no `rw` gives a read-only bind.
set -u

BOX=81
isolate --box-id=$BOX --cleanup 2>/dev/null
ROOT=$(isolate --box-id=$BOX --cg --init 2>/dev/null)
B="$ROOT/box"

cat > "$B/probe.c" <<'C'
#include <stdio.h>
int main(void) {
    FILE *f = fopen("scratch", "w");
    printf("write in box : %s\n", f ? "ALLOWED" : "denied");
    if (f) fclose(f);
    f = fopen("model.bin", "rb");
    printf("read model   : %s\n", f ? "ok" : "denied");
    if (f) fclose(f);
    fflush(stdout);
    return 0;
}
C
cd "$B" || exit 1
head -c 1048576 /dev/urandom > model.bin

isolate --box-id=$BOX --cg --run --cg-mem=4194304 --processes=128 --time=60 \
    -E PATH '--dir=box=./box:rw' -- /usr/bin/gcc -O2 probe.c -o probe 2>&1 | head -2

echo
echo "=== (1) no --dir rule at all: what is the default? ==="
isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 --time=10 \
    -- ./probe 2>&1 | head -3

echo
echo "=== (2) delete the default rule, then add a bare rule (no rw) ==="
isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 --time=10 \
    '--dir=box=' "--dir=box=$B" -- ./probe 2>&1 | head -3

echo
echo "=== (3) same but with the shorthand ./box ==="
isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 --time=10 \
    '--dir=box=' '--dir=box=./box' -- ./probe 2>&1 | head -3

echo
echo "=== (4) can it still exec its own binary when the box is read-only? ==="
echo "    (the binary is loaded by the kernel, not read by the program)"

isolate --box-id=$BOX --cleanup 2>/dev/null