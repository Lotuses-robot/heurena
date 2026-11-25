#!/bin/bash
# The full spike: does isolate carry a Heurena evaluation end to end?
#
# 1. compile with one permission profile
# 2. run with a different one (read-only, 1 process, less memory)
# 3. two players in two boxes, judge relaying
# 4. a 64 MiB model file inside the box
set -u

BOX_A=71
BOX_B=72
for b in $BOX_A $BOX_B; do isolate --box-id=$b --cleanup 2>/dev/null; done

RA=$(isolate --box-id=$BOX_A --cg --init 2>/dev/null)
RB=$(isolate --box-id=$BOX_B --cg --init 2>/dev/null)
A="$RA/box"
B="$RB/box"
echo "box A: $A"
echo "box B: $B"
test -d "$A" && test -d "$B" || { echo "init failed"; exit 1; }

# A player that answers every move with a fixed one, and reports what it sees.
cat > "$A/player.cpp" <<'CPP'
#include <cstdio>
#include <cstring>
int main() {
    char line[256];
    while (fgets(line, sizeof line, stdin)) {
        if (strncmp(line, "end", 3) == 0) break;
        int r = -1, c = -1;
        if (sscanf(line, "move %d %d", &r, &c) == 2) {
            printf("saw %d %d\n", r, c);
        } else {
            printf("saw nothing\n");
        }
        fflush(stdout);
    }
    return 0;
}
CPP

# A program that reports what it can and cannot do at run time.
cat > "$B/probe.c" <<'C'
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <string.h>
int main(void) {
    FILE *f = fopen("model.bin", "rb");
    long sz = 0;
    if (f) { fseek(f, 0, SEEK_END); sz = ftell(f); fclose(f); }
    printf("read model.bin : %ld bytes\n", sz);
    f = fopen("scratch", "w");
    printf("write in box   : %s\n", f ? "ALLOWED" : "denied");
    if (f) fclose(f);
    printf("fork           : %s\n",
           system("/bin/true") == 0 ? "ALLOWED" : "denied");
    printf("exec /bin/ls   : %s\n",
           system("/bin/ls / > /dev/null 2>&1") == 0 ? "ALLOWED" : "denied");
    fflush(stdout);
    return 0;
}
C

echo
echo "=============================================================="
echo "1. COMPILE (box read-write, 4 GiB, 128 processes)"
echo "=============================================================="
cd "$A" || exit 1
isolate --box-id=$BOX_A --cg --run --cg-mem=4194304 --processes=128 --time=120 \
    -E PATH '--dir=box=./box:rw' \
    -- /usr/bin/g++ -O2 -std=c++17 player.cpp -o player 2>&1 | head -3
echo "  player built: $(test -f ./player && echo YES || echo no)"

cd "$B" || exit 1
isolate --box-id=$BOX_B --cg --run --cg-mem=4194304 --processes=128 --time=120 \
    -E PATH '--dir=box=./box:rw' \
    -- /usr/bin/gcc -O2 probe.c -o probe 2>&1 | head -3
echo "  probe built : $(test -f ./probe && echo YES || echo no)"

echo
echo "=============================================================="
echo "2. 64 MiB model.bin"
echo "=============================================================="
head -c 67108864 /dev/urandom > "$B/model.bin"
echo "  wrote $(stat -c %s "$B/model.bin") bytes"
echo "  RUN (read-only default, 512 MiB, 1 process):"
isolate --box-id=$BOX_B --cg --run --cg-mem=524288 --processes=1 --time=10 \
    -- ./probe 2>&1 | head -8

echo
echo "=============================================================="
echo "3. TWO PLAYERS, judge relaying (read-only boxes)"
echo "=============================================================="
cd "$A" || exit 1
isolate --box-id=$BOX_A --cg --run --cg-mem=524288 --processes=1 --time=10 \
    -- ./player < /dev/null > /dev/null 2>&1 &
sleep 0.2
# start both with pipes, relay a few moves
python3 - "$A" "$B" "$BOX_A" "$BOX_B" <<'PY'
import subprocess, sys, time
a_dir, b_dir, box_a, box_b = sys.argv[1:5]

def start(box, cwd, prog):
    return subprocess.Popen(
        ["isolate", f"--box-id={box}", "--cg", "--run",
         "--cg-mem=524288", "--processes=1", "--time=10", "--", prog],
        cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, bufsize=1)

pa = start(box_a, a_dir, "./player")
pb = start(box_b, b_dir, "./probe")
time.sleep(0.3)

for i in range(3):
    pa.stdin.write(f"move {i} {i+1}\n")
    pa.stdin.flush()
    line = pa.stdout.readline().strip()
    print(f"  player answered: {line!r}")

pa.stdin.write("end\n")
pa.stdin.flush()
pa.wait(timeout=10)

out = []
while True:
    line = pb.stdout.readline()
    if not line:
        break
    out.append(line.strip())
    if len(out) >= 4:
        break
print("  probe in run phase:")
for line in out:
    print(f"    {line}")
pb.kill()
PY

for b in $BOX_A $BOX_B; do isolate --box-id=$b --cleanup 2>/dev/null; done
echo
echo "(done)"