#!/bin/bash
# Same question as verify_pids_numpy.sh, but root builds the cgroup and hands
# it to `heurena` first -- a cgroup created by root is root-owned, so heurena
# cannot join it without a chown.
#
# Question: does cgroup v2 pids.max count THREADS (as RLIMIT_NPROC does), or
# only processes? If it counts threads, then unisolate's procLimit=8 already
# blocks numpy today, and "numpy players" is not a new isolate problem.
set -u

RUNAS="setpriv --reuid=heurena --regid=heurena --init-groups"
HEUR_UID=$(id -u heurena)
HEUR_GID=$(id -g heurena)
CG=/sys/fs/cgroup/pidprobe

for LIMIT in 1 8 32 64; do
    echo "=== pids.max=$LIMIT ==="
    rmdir "$CG" 2>/dev/null
    mkdir -p "$CG" || { echo "  cannot create cgroup"; exit 1; }
    echo $LIMIT > "$CG/pids.max"
    chown "$HEUR_UID:$HEUR_GID" "$CG"
    chmod 0775 "$CG"
    $RUNAS /usr/bin/python3 - "$CG" <<'PY'
import os, sys
cg = sys.argv[1]
try:
    with open(os.path.join(cg, "cgroup.procs"), "w") as f:
        f.write(str(os.getpid()))
    print("  joined cgroup ok", flush=True)
except OSError as e:
    print("  could not join:", e, flush=True)
    sys.exit(0)
try:
    import numpy as np
    a = np.arange(1000, dtype=np.float64)
    print("  numpy import OK", np.__version__, flush=True)
except Exception as e:
    print("  numpy import FAILED:", type(e).__name__, str(e)[:100], flush=True)
print("  pids.current:", open(os.path.join(cg, "pids.current")).read().strip(), flush=True)
PY
    rmdir "$CG" 2>/dev/null
    echo
done

echo "=== does a plain fork work at pids.max=8? ==="
rmdir "$CG" 2>/dev/null; mkdir -p "$CG"; echo 8 > "$CG/pids.max"
chown "$HEUR_UID:$HEUR_GID" "$CG"; chmod 0775 "$CG"
$RUNAS /usr/bin/python3 - "$CG" <<'PY'
import os, sys
with open(os.path.join(sys.argv[1], "cgroup.procs"), "w") as f:
    f.write(str(os.getpid()))
pids = [os.fork() for _ in range(6)]
for p in pids:
    os.waitpid(p, 0)
print("  6 sequential forks ok", flush=True)
PY
rmdir "$CG" 2>/dev/null

echo
echo "(done)"