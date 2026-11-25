#!/bin/bash
# Two things the architecture depends on, both about threads.
#
# A. Does isolate's --time (cumulative CPU) count THREADS, or only the main
#    thread and forked children? If threads escape the budget, allowing
#    --processes>1 lets a player buy 18x the CPU.
#
# B. Does the thread count change floating-point results? If OPENBLAS_NUM_THREADS=1
#    and =18 give different matmul sums, then "same ruler for everyone" requires
#    pinning the thread count -- a competition-fairness argument, not a perf one.
set -u

RUNAS="setpriv --reuid=heurena --regid=heurena --init-groups"
BOX=914
$RUNAS isolate --box-id=$BOX --cg --cleanup >/dev/null 2>&1
ROOT=$($RUNAS isolate --box-id=$BOX --cg --init 2>&1)
B="$ROOT/box"
chmod 0777 "$B"

echo "=== A. does --time count thread CPU? ==="
cat > "$B/spin.py" <<'PY'
import threading, time, sys
n = int(sys.argv[1])
def burn(sec):
    t = time.process_time()
    while time.process_time() - t < sec:
        pass
ths = [threading.Thread(target=burn, args=(3.0,)) for _ in range(n)]
for t in ths: t.start()
for t in ths: t.join()
print("done", flush=True)
PY
chmod 0644 "$B/spin.py"

for N in 1 4; do
    M=/tmp/iso914_a$N.meta; rm -f "$M"
    $RUNAS isolate --box-id=$BOX --cg --run --cg-mem=524288 --processes=64 \
        --time=1 --silent --meta="$M" -- /usr/bin/python3 ./spin.py $N >/dev/null 2>&1
    echo "  $N thread(s) burning 3 s each, --time=1: time=$(grep '^time:' "$M" | cut -d: -f2) status=$(grep '^status:' "$M" | cut -d: -f2)"
done
echo "  ^ 1 thread sees ~1.0 either way; 4 threads seeing ~1.0 means threads COUNT"
echo "    (they would finish 4x3s=12s of work but still be killed at 1s of CPU)"

# reset for the next phase
$RUNAS isolate --box-id=$BOX --cg --cleanup >/dev/null 2>&1
ROOT=$($RUNAS isolate --box-id=$BOX --cg --init 2>&1); B="$ROOT/box"; chmod 0777 "$B"

echo
echo "=== B. does thread count change the numbers? ==="
cat > "$B/mm.py" <<'PY'
import os, numpy as np
np.random.seed(12345)
a = np.random.rand(600, 600)
b = np.random.rand(600, 600)
c = a @ b
print("threads_env=%s sum=%.17g" % (os.environ.get("OPENBLAS_NUM_THREADS"), float(c.sum())), flush=True)
PY
chmod 0644 "$B/mm.py"

M=/tmp/iso914_b.meta
for T in 1 18; do
    rm -f "$M"
    $RUNAS isolate --box-id=$BOX --cg --run --cg-mem=1048576 --processes=64 \
        --time=120 --silent --meta="$M" -E OPENBLAS_NUM_THREADS=$T \
        -- /usr/bin/python3 ./mm.py 2>&1 | head -2
    echo "    cpu=$(grep '^time:' "$M" | cut -d: -f2) wall=$(grep '^time-wall:' "$M" | cut -d: -f2)"
done
echo "  ^ identical sums means thread count is numerically safe;"
echo "    different sums means the platform must pin it for fairness"

echo
echo "=== C. same matmul under --processes=2 (threads unavailable) vs OPENBLAS=1 ==="
M=/tmp/iso914_c.meta; rm -f "$M"
$RUNAS isolate --box-id=$BOX --cg --run --cg-mem=1048576 --processes=2 \
    --time=120 --silent --meta="$M" -- /usr/bin/python3 ./mm.py 2>&1 | head -3

$RUNAS isolate --box-id=$BOX --cg --cleanup >/dev/null 2>&1
rm -f /tmp/iso914_*.meta
echo
echo "(done)"