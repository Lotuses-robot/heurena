#!/bin/bash
# Which directories does g++ actually need inside the sandbox?
#
# Guessing at --dir rules produced "cannot find 'ld'" and "cstdio: No such
# file". This asks the compiler instead: run it once with every candidate
# mounted, and see which paths it opens.
set -u

BOX=51
isolate --box-id=$BOX --cleanup 2>/dev/null
ROOT=$(isolate --box-id=$BOX --cg --init 2>/dev/null)
BOXDIR="$ROOT/box"
test -d "$BOXDIR" || { echo "no box dir at $BOXDIR"; exit 1; }

cat > "$BOXDIR/hello.cpp" <<'CPP'
#include <cstdio>
#include <array>
#include <vector>
int main() { printf("ok\n"); }
CPP

echo "=== 候选目录 ==="
for d in /bin /sbin /lib /lib64 /usr /etc /proc /dev; do
    [ -e "$d" ] && echo "  $d"
done
echo

# Mount every candidate, then compile.
ARGS=()
for d in /bin /sbin /lib /lib64 /usr /etc /proc /dev; do
    [ -e "$d" ] && ARGS+=("--dir=$d")
done

echo "=== 编译（cwd 在 box 里，相对路径）==="
cd "$BOXDIR" || exit 1
isolate --box-id=$BOX --cg --run \
    --cg-mem=4194304 --processes=128 --time=120 \
    "${ARGS[@]}" \
    -- /usr/bin/g++ -O2 -std=c++17 hello.cpp -o prog 2>&1 | head -8
echo "  exit=$?"

echo
echo "=== 产物 ==="
ls -la "$BOXDIR/prog" 2>/dev/null || echo "  没有产物"

echo
echo "=== 运行 ==="
isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=1 --time=10 \
    "${ARGS[@]}" -- ./prog 2>&1 | head -5

echo
echo "=== box 里最终有什么 ==="
ls -la "$BOXDIR" | head -8

isolate --box-id=$BOX --cleanup 2>/dev/null