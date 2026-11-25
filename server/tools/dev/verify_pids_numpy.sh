#!/bin/bash
# Is "numpy cannot import under a process limit" a NEW problem introduced by
# isolate, or does it already happen today under unisolate?
#
# The two enforce differently:
#   unisolate: cgroup v2 pids.max   (heuristically: tasks, threads included?)
#   isolate:   RLIMIT_NPROC         (definitely counts threads)
#
# If pids.max also counts threads, then procLimit=8 already breaks numpy in
# production today, and model.bin's whole motivation (numpy players) is
# dead on arrival regardless of the sandbox. Worth knowing before designing
# around it.
set -u

RUNAS="setpriv --reuid=heurena --regid=heurena --init-groups"
CG=/sys/fs/cgroup/pidprobe
NPPID=$$

cleanup() { rmdir "$CG" 2>/dev/null; }
trap cleanup EXIT

echo "=== how many threads does numpy want? ==="
$RUNAS /usr/bin/python3 -c "import os; print('cpus:', os.cpu_count())" 2>&1

for LIMIT in 1 8 32; do
    echo
    echo "=== pids.max=$LIMIT ==="
    rmdir "$CG" 2>/dev/null; mkdir -p "$CG" || { echo "  cannot create cgroup"; exit 1; }
    if ! echo $LIMIT > "$CG/pids.max" 2>/dev/null; then
        echo "  cannot write pids.max (controller not delegated here)"
        rmdir "$CG"; continue
    fi
    # run as heurena inside this cgroup
    setpriv --reuid=heurena --regid=heurena --init-groups \
        /usr/bin/python3 - "$CG" <<'PY'
import os, sys
cg = sys.argv[1]
# move ourselves into the cgroup (we are already heurena here)
try:
    with open(os.path.join(cg, "cgroup.procs"), "w") as f:
        f.write(str(os.getpid()))
except OSError as e:
    print("  could not join cgroup:", e, flush=True)
    sys.exit(0)
try:
    import numpy as np
    a = np.arange(1000, dtype=np.float64)
    print("  numpy import OK", np.__version__, flush=True)
except Exception as e:
    print("  numpy import FAILED:", type(e).__name__, str(e)[:120], flush=True)
PY
    echo "  pids.current after: $(cat "$CG/pids.current" 2>/dev/null)"
    rmdir "$CG" 2>/dev/null
done

echo
echo "=== control: no cgroup limit, but OPENBLAS_NUM_THREADS is unset ==="
$RUNAS /usr/bin/python3 -c "import numpy; print('  numpy import OK', numpy.__version__)" 2>&1 | tail -2

echo
echo "(done)"