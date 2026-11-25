#!/bin/bash
# Does cgroup v2 pids.max count threads, the way RLIMIT_NPROC does?
#
# Why it matters: unisolate enforces procLimit via pids.max (cgroup.py:304),
# the pack declares procLimit=8, and numpy's OpenBLAS wants one thread per
# core (18 here). If pids.max counts threads, numpy already cannot import in
# production today and model.bin's premise needs rethinking. If it counts only
# processes, then isolate's --processes=1 introduces a NEW restriction.
#
# Runs as root on purpose: a cgroup made by root rejects other uids in
# cgroup.procs, so testing as heurena kept hitting EACCES and proving nothing.
set -u

CG=/sys/fs/cgroup/pidprobe

probe() {
    local limit=$1
    rmdir "$CG" 2>/dev/null
    mkdir -p "$CG" || { echo "  cannot create cgroup"; return 1; }
    if ! printf '%s\n' "$limit" > "$CG/pids.max" 2>/dev/null; then
        echo "  pids.max=$limit REJECTED"
        rmdir "$CG" 2>/dev/null
        return 1
    fi
    echo "=== pids.max=$limit ==="
    python3 - "$CG" <<'PY'
import os, sys
cg = sys.argv[1]
with open(os.path.join(cg, "cgroup.procs"), "w") as f:
    f.write(str(os.getpid()))
print("  joined; pids.current =", open(os.path.join(cg, "pids.current")).read().strip())
try:
    import numpy
    a = numpy.arange(1000, dtype=numpy.float64)
    print("  numpy OK", numpy.__version__)
except Exception as e:
    print("  numpy FAILED:", type(e).__name__, str(e)[:100])
print("  pids.current after numpy =",
      open(os.path.join(cg, "pids.current")).read().strip())
PY
    rmdir "$CG" 2>/dev/null
}

probe 1
probe 8
probe 32
probe 64

echo
echo "=== control: threads spawned by hand under pids.max=8 ==="
rmdir "$CG" 2>/dev/null; mkdir -p "$CG"; printf '8\n' > "$CG/pids.max"
python3 - "$CG" <<'PY'
import os, sys, threading
cg = sys.argv[1]
with open(os.path.join(cg, "cgroup.procs"), "w") as f:
    f.write(str(os.getpid()))
made = []
def spin():
    import time; time.sleep(2)
for i in range(12):
    t = threading.Thread(target=spin, daemon=True)
    try:
        t.start(); made.append(i)
    except RuntimeError as e:
        print("  thread %d failed: %s" % (i, e)); break
print("  threads created: %d of 12 asked" % len(made))
print("  pids.current:", open(os.path.join(cg, "pids.current")).read().strip())
PY
rmdir "$CG" 2>/dev/null
echo
echo "(done)"