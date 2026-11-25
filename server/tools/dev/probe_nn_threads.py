"""Does multi-threading actually help a neural player? Measured, not assumed.

The sandbox sets `procLimit: 8`, and `pids.max` counts threads. numpy's BLAS
opens one thread per core (18 here) by default, so a player who does nothing
gets *killed at import*. A player who sets one thread avoids that. The open
question is whether threads 2..8 buy anything.

Two effects pull opposite ways:
  * more threads -> more parallel float throughput on big tensors
  * more threads -> per-thread setup cost, and 15x15 tensors are tiny

This measures wall clock AND cgroup CPU, because the platform bills CPU:
if 8 threads do the work in 1/4 the wall time but 2x the CPU, the player is
worse off -- they have a fixed CPU budget, not a fixed wall clock.

Run in WSL:

    python3 probe_nn_threads.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile

#: Thread counts to test. 1 is what the statement tells players to use;
#: 2..8 is the most the cage allows; 18 is what numpy picks by itself.
THREADS = (1, 2, 4, 8, 18)

BENCH = '''
import os, sys, time
import numpy as np

N = 15
CH = int(sys.argv[1])
LAYERS = int(sys.argv[2])
REPS = int(sys.argv[3])

rng = np.random.default_rng(0)
x = rng.random((1, 5, N, N), dtype=np.float32)
weights = [rng.standard_normal((CH, CH, 3, 3)).astype(np.float32) * 0.09
           for _ in range(LAYERS)]
w_in = rng.standard_normal((CH, 5, 3, 3)).astype(np.float32) * 0.09


def conv3x3(inp, w):
    b, c, h, wd = inp.shape
    out = np.zeros((b, w.shape[0], h, wd), dtype=np.float32)
    padded = np.pad(inp, ((0, 0), (0, 0), (1, 1), (1, 1)))
    for i in range(3):
        for j in range(3):
            patch = padded[:, :, i:i + h, j:j + wd]
            out += np.einsum("bchw,oc->bohw", patch, w[:, :, i, j],
                             optimize=True)
    return out


def forward():
    h = conv3x3(x, w_in)
    np.maximum(h, 0, out=h)
    for w in weights:
        h = conv3x3(h, w)
        np.maximum(h, 0, out=h)
    return h


forward()                                  # warm up

# CLOCK_THREAD_CPUTIME_ID is this process only, all threads summed.
t0_wall = time.perf_counter()
t0_cpu = time.thread_time()
for _ in range(REPS):
    forward()
wall_ms = (time.perf_counter() - t0_wall) * 1000 / REPS
cpu_ms = (time.thread_time() - t0_cpu) * 1000 / REPS
print(f"{wall_ms:.3f} {cpu_ms:.3f}")
'''

#: Shapes worth testing: a small net, the statement's realistic target, and
#: one big enough that parallelism could plausibly pay.
SHAPES = [
    ("small   64x6   (0.2M)", 64, 6, 200),
    ("typical 128x10 (1.5M)", 128, 10, 100),
    ("large   256x16 (9.4M)", 256, 16, 20),
]


def run(ch: int, layers: int, reps: int, threads: int) -> tuple[float, float]:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(BENCH)
        path = f.name
    try:
        env = {
            **os.environ,
            "OPENBLAS_NUM_THREADS": str(threads),
            "OMP_NUM_THREADS": str(threads),
            "MKL_NUM_THREADS": str(threads),
        }
        proc = subprocess.run(
            [sys.executable, path, str(ch), str(layers), str(reps)],
            capture_output=True, text=True, env=env, timeout=600)
        if proc.returncode != 0:
            return (float("nan"), float("nan"))
        wall, cpu = proc.stdout.split()
        return float(wall), float(cpu)
    finally:
        os.unlink(path)


def main() -> int:
    print("=" * 80)
    print("THREAD COUNT: WALL TIME vs CPU TIME (the platform bills CPU)")
    print("=" * 80)
    print()

    for label, ch, layers, reps in SHAPES:
        print(f"--- {label} ---")
        print(f"  {'threads':>7} {'wall ms':>9} {'cpu ms':>9} "
              f"{'cpu/wall':>9} {'vs 1 thread':>12}")
        base_wall = base_cpu = None
        for t in THREADS:
            wall, cpu = run(ch, layers, reps, t)
            if wall != wall:            # NaN -> the process died
                print(f"  {t:7} {'CRASHED':>9}")
                continue
            if t == 1:
                base_wall, base_cpu = wall, cpu
            ratio = cpu / wall if wall else 0
            speed = f"{base_wall / wall:.2f}x wall" if base_wall else ""
            print(f"  {t:7} {wall:9.2f} {cpu:9.2f} {ratio:9.2f} {speed:>12}")
        print()

    print("=" * 80)
    print("WHAT THIS MEANS")
    print("=" * 80)
    print("""
  The player has a CPU budget, not a wall-clock budget. A thread count is
  only better if it reduces CPU time. Wall time only matters against the
  separate wall clock (60 s), which is a no-hang detector, not the limit.

  Read the table above: pick the thread count with the lowest cpu ms.
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())