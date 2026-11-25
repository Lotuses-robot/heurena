#!/bin/bash
# numpy failed to import under --processes=1 because OpenBLAS wants threads.
# We already know OPENBLAS_NUM_THREADS=1 fixes the import in unisolate. Is it
# enough under isolate, and is --processes=2 also enough?
#
# This matters: the neural-network submissions the model.bin work exists for
# are numpy players. If they cannot even import under the run profile, the
# whole format is pointless.
set -u

BOX=906
ISO="isolate --box-id=$BOX --cg"
$ISO --cleanup 2>/dev/null
ROOT=$($ISO --init) || { echo "init failed"; exit 1; }
B="$ROOT/box"; cd "$B" || exit 1

cat > np.py <<'PY'
import os, sys
print("OPENBLAS_NUM_THREADS=%r" % os.environ.get("OPENBLAS_NUM_THREADS"), flush=True)
try:
    import numpy as np
    a = np.arange(1000000, dtype=np.float64).reshape(1000, 1000)
    b = a @ a
    print("numpy ok", np.__version__, "matmul sum %.1f" % float(b.sum()), flush=True)
except Exception as e:
    print("numpy FAILED:", type(e).__name__, e, flush=True)
PY

probe() {  # probe <label> <processes> <extra isolate args...>
    local label=$1 procs=$2; shift 2
    local out
    out=$($ISO --run --cg-mem=524288 --processes="$procs" --time=60 --silent \
          "$@" -- /usr/bin/python3 ./np.py 2>&1 | head -3)
    echo "  $label:"
    echo "$out" | sed 's/^/    /'
}

echo "=== A. processes=1, no env ==="
probe "p=1 bare" 1

echo
echo "=== B. processes=1, OPENBLAS_NUM_THREADS=1 ==="
probe "p=1 +ob1" 1 -E OPENBLAS_NUM_THREADS=1

echo
echo "=== C. processes=2, no env ==="
probe "p=2 bare" 2

echo
echo "=== D. processes=1, OPENBLAS=1 + OMP=1 + MKL=1 ==="
probe "p=1 +all" 1 -E OPENBLAS_NUM_THREADS=1 -E OMP_NUM_THREADS=1 -E MKL_NUM_THREADS=1

$ISO --cleanup 2>/dev/null
echo
echo "(done)"