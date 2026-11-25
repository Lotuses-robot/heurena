#!/bin/bash
# Does isolate really give two permission profiles in one box?
set -u
BOX=33
isolate --box-id=$BOX --cleanup 2>/dev/null

ROOT=$(isolate --box-id=$BOX --cg --init 2>/dev/null)
echo "box root: [$ROOT]"
B="$ROOT/box"
echo "box dir : $B"
test -d "$B" || { echo "FAIL: no box dir"; exit 1; }
stat -c "box mode: %a  owner: %U" "$B"

cat > "$B/m.cpp" <<'CPP'
#include <cstdio>
int main() { printf("program ran\n"); return 0; }
CPP
cat > "$B/wander.c" <<'C'
#include <cstdio>
#include <stdlib.h>
#include <sys/stat.h>
int main(void) {
    FILE *f = fopen("m.cpp", "r");
    printf("read m.cpp    : %s\n", f ? "ok" : "denied");
    if (f) fclose(f);
    f = fopen("scratch", "w");
    printf("write in box  : %s\n", f ? "ALLOWED" : "denied");
    if (f) fclose(f);
    printf("mkdir in box  : %s\n", mkdir("sub2", 0755) == 0 ? "ALLOWED" : "denied");
    f = fopen("sneaky/x", "w");
    printf("write sneaky/ : %s\n", f ? "ALLOWED" : "denied");
    if (f) fclose(f);
    fflush(stdout);
    return 0;
}
C

echo
echo "=== PHASE 1: compile, box read-write ==="
cd "$B" || exit 1
isolate --box-id=$BOX --cg --run --cg-mem=4194304 --processes=64 --time=60 \
    '--dir=box=./box:rw' --dir=/usr --dir=/lib --dir=/lib64 \
    -- /usr/bin/g++ -O2 -std=c++17 m.cpp -o prog 2>&1 | head -3
echo "  g++ m.cpp exit=$?"
isolate --box-id=$BOX --cg --run --cg-mem=4194304 --processes=64 --time=60 \
    '--dir=box=./box:rw' --dir=/usr --dir=/lib --dir=/lib64 \
    -- /usr/bin/gcc -O2 wander.c -o wander 2>&1 | head -3
echo "  gcc wander.c exit=$?"
isolate --box-id=$BOX --cg --run '--dir=box=./box:rw' -- /bin/mkdir sneaky 2>&1
echo "  contents: $(ls "$B" | tr '\n' ' ')"

echo
echo "=== PHASE 2: run, box READ-ONLY (isolate default) ==="
cd "$B" || exit 1
isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 --time=10 \
    -- ./wander 2>&1 | head -10
echo "  exit=$?"

echo
echo "=== PHASE 3: the real program, same read-only box ==="
isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 --time=10 \
    -- ./prog 2>&1 | head -5
echo "  exit=$?"

isolate --box-id=$BOX --cleanup 2>/dev/null
echo
echo "(done)"