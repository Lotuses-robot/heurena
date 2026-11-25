"""What neural network can a player actually run inside the CPU budget?

Previous estimates divided the CPU budget by 225 (a full board). Real games
end far sooner: median 14 moves per side, p95 32. So each decision has 7x
more time than assumed.

This measures a real forward pass in numpy -- single-threaded BLAS, because
the sandbox's procLimit: 8 makes the default 18 threads a crash, and because
a contestant who follows the statement will set OPENBLAS_NUM_THREADS=1.

Run in WSL with the sandbox's python:

    python3 probe_nn_budget_real.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile

#: Real game lengths from production (2805 settled games).
MOVES_MEDIAN = 14
MOVES_P95 = 32

BUDGETS_MS = (5_000, 10_000, 20_000)

#: A conv-net shaped like what a contestant would write: a few conv layers
#: on a 15x15 board, then a policy head. Costs scale with channels^2.
NET = '''
import os, sys, time
import numpy as np

CH = int(sys.argv[1])
LAYERS = int(sys.argv[2])
BATCH = 1
N = 15

rng = np.random.default_rng(0)
# 5 input planes: own stones, opponent stones, two liberties, colour
x = rng.random((BATCH, 5, N, N), dtype=np.float32)
weights = [rng.standard_normal((CH, CH, 3, 3)).astype(np.float32) * 0.1
           for _ in range(LAYERS)]
w_in = rng.standard_normal((CH, 5, 3, 3)).astype(np.float32) * 0.1
w_policy = rng.standard_normal((N * N, CH * N * N)).astype(np.float32) * 0.01


def conv3x3(inp, w):
    """Naive im2col-free 3x3 conv via stride tricks -- what numpy can do."""
    b, c, h, wd = inp.shape
    out = np.zeros((b, w.shape[0], h, wd), dtype=np.float32)
    padded = np.pad(inp, ((0, 0), (0, 0), (1, 1), (1, 1)))
    for i in range(3):
        for j in range(3):
            patch = padded[:, :, i:i + h, j:j + wd]        # (b,c,h,w)
            out += np.einsum("bchw,oc->bohw", patch, w[:, :, i, j],
                             optimize=True)
    return out


def forward():
    h = conv3x3(x, w_in)
    np.maximum(h, 0, out=h)
    for w in weights:
        h = conv3x3(h, w)
        np.maximum(h, 0, out=h)
    flat = h.reshape(flat_dim)
    return w_policy @ flat


flat_dim = CH * N * N
# warm up once so the timing is steady-state, not first-call
forward()

reps = 20
t0 = time.process_time()
for _ in range(reps):
    forward()
cpu_ms = (time.process_time() - t0) * 1000 / reps
print(f"{CH} {LAYERS} {cpu_ms:.3f} {CH*CH*9*LAYERS/1e6:.2f}")
'''

#: Model size in float32 MB for a given channel count and layer count.
def params(ch: int, layers: int) -> int:
    return (5 * ch * 9) + (layers - 1) * ch * ch * 9 + (15 * 15) * (ch * 15 * 15)

def memory_mb(ch: int, layers: int) -> float:
    return params(ch, layers) * 4 / (1024 * 1024)


def timed(ch: int, layers: int) -> float | None:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(NET)
        path = f.name
    try:
        env = {**os.environ, "OPENBLAS_NUM_THREADS": "1",
               "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
        proc = subprocess.run([sys.executable, path, str(ch), str(layers)],
                              capture_output=True, text=True, env=env,
                              timeout=300)
        if proc.returncode != 0:
            return None
        return float(proc.stdout.split()[2])
    finally:
        os.unlink(path)


def main() -> int:
    print("=" * 78)
    print("NEURAL FORWARD PASS COST (numpy, single-threaded BLAS)")
    print("=" * 78)
    print(f"  real game length: median {MOVES_MEDIAN} moves/side, "
          f"p95 {MOVES_P95}")
    print()

    shapes = [(16, 3), (32, 4), (48, 5), (64, 6), (96, 8), (128, 10)]
    rows = []
    print(f"  {'ch':>4} {'layers':>7} {'params':>10} {'weights':>9} "
          f"{'ms/move':>9}")
    for ch, layers in shapes:
        ms = timed(ch, layers)
        p = params(ch, layers)
        mb = memory_mb(ch, layers)
        if ms is None:
            print(f"  {ch:4} {layers:7} {p:10,} {mb:8.1f}MB    failed")
            continue
        rows.append((ch, layers, p, mb, ms))
        print(f"  {ch:4} {layers:7} {p:10,} {mb:8.1f}MB {ms:9.2f}")

    print()
    print("=" * 78)
    print("DOES IT FIT A GAME?")
    print("=" * 78)
    for budget in BUDGETS_MS:
        print(f"\n  budget {budget} ms ({budget/1000:.0f}s of CPU per side)")
        for games, moves in (("median game", MOVES_MEDIAN),
                             ("p95 game", MOVES_P95)):
            print(f"    {games} ({moves} moves) -> "
                  f"{budget/moves:6.1f} ms per decision")
        for ch, layers, p, mb, ms in rows:
            fit_med = MOVES_MEDIAN * ms <= budget
            fit_p95 = MOVES_P95 * ms <= budget
            def mark(ok):
                return "ok " if ok else "OVER"
            print(f"      {ch:3}ch x{layers:<2} ({mb:5.1f}MB, {ms:6.2f}ms/move)"
                  f"  median:{mark(fit_med)}  p95:{mark(fit_p95)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())