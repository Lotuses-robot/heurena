#!/bin/bash
# Does numpy's default thread count crash a player under procLimit: 8?
#
# Claim to check: `import numpy` + a matmul inside a cgroup with pids.max=8
# dies with "pthread_create failed", which the platform records as a
# `crashed` violation and freezes the submission.
set -u

CGROUP=/sys/fs/cgroup/npcheck
mkdir -p "$CGROUP"
echo 8 > "$CGROUP/pids.max"

run() {
    label="$1"
    shift
    echo "=== $label ==="
    sh -c "echo \$\$ > $CGROUP/cgroup.procs; exec $(printf '%q ' "$@")" 2>&1 | tail -8
    echo "  exit=$?"
    echo
}

MATMUL='import numpy as np
a = np.random.rand(400, 400)
b = a @ a.T
print("ok", float(b.sum()))'

run "pids.max=8, default threads" \
    python3 -E -s -c "$MATMUL"

run "pids.max=8, OPENBLAS_NUM_THREADS=1" \
    env OPENBLAS_NUM_THREADS=1 python3 -E -s -c "$MATMUL"

run "no cgroup limit, default threads (control)" \
    python3 -E -s -c "$MATMUL"

rmdir "$CGROUP" 2>/dev/null
echo "(done)"