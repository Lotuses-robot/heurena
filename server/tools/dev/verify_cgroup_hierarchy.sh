#!/bin/bash
# Does a child cgroup with no memory.max of its own get bounded by its
# parent's memory.max?
#
# Why it matters: the sandbox creates EV/judge for the judge's pid
# (paths.py:40-50) but never writes memory.max into it -- only into EV
# (evaluation.py:154). If cgroup v2 enforces limits hierarchically, the judge
# is already bounded by EV's budget and "judge has no memory limit" is false.
# If not, the judge really is unlimited today, and the new architecture must
# give it an explicit budget.
set -u

PARENT=/sys/fs/cgroup/memprobe
CHILD=$PARENT/judge

rmdir "$CHILD" 2>/dev/null; rmdir "$PARENT" 2>/dev/null
mkdir -p "$CHILD" || { echo "cannot create cgroup"; exit 1; }

echo "=== setup: parent 64 MB, child unlimited ==="
printf '%s\n' 67108864 > "$PARENT/memory.max"
printf '%s\n' 0        > "$PARENT/memory.swap.max" 2>/dev/null
printf '%s\n' max      > "$CHILD/memory.max"
echo "  parent memory.max: $(cat "$PARENT/memory.max")"
echo "  child  memory.max: $(cat "$CHILD/memory.max")"

echo
echo "=== allocate 200 MB in the CHILD cgroup ==="
python3 - "$CHILD" <<'PY'
import os, sys
child = sys.argv[1]
try:
    with open(os.path.join(child, "cgroup.procs"), "w") as f:
        f.write(str(os.getpid()))
    print("  joined child", flush=True)
    b = bytearray(200 << 20)
    for i in range(0, len(b), 4096):
        b[i] = 1
    print("  ALLOCATED 200 MB -- parent limit did NOT apply", flush=True)
except MemoryError:
    print("  MemoryError -- parent limit applied", flush=True)
PY
rc=$?
echo "  exit=$rc (137 = SIGKILL by OOM killer)"

echo
echo "  parent memory.peak: $(cat "$PARENT/memory.peak" 2>/dev/null)"
echo "  child  memory.peak: $(cat "$CHILD/memory.peak" 2>/dev/null)"
echo "  parent memory.events: $(tr '\n' ' ' < "$PARENT/memory.events" 2>/dev/null)"
echo "  child  memory.events: $(tr '\n' ' ' < "$CHILD/memory.events" 2>/dev/null)"

rmdir "$CHILD" 2>/dev/null; rmdir "$PARENT" 2>/dev/null
echo
echo "(done)"