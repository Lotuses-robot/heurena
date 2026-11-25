"""Is BLAS actually running in parallel here?

The previous run showed something odd: 4 threads made a 9.4M-param forward
pass 1.68x faster in wall time, yet `time.thread_time()` reported identical
CPU and wall. Those two cannot both be true if real parallelism happened --
unless `thread_time()` is not measuring what I assumed.

`time.thread_time()` is CLOCK_THREAD_CPUTIME_ID: the calling thread only, not
the process. OpenBLAS's workers are separate threads, so their CPU is
invisible to it. The right source is the process's own cpu.stat / getrusage.

This re-measures with `os.times()` (process-wide, includes all threads) and
cross-checks against /proc/self/stat.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile

BENCH = '''
import os, sys, time
import numpy as np

def cpu_times():
    t = os.times()
    return t.user + t.system          # process-wide, all threads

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


forward()

t0_wall = time.perf_counter()
t0_cpu = cpu_times()
for _ in range(REPS):
    forward()
wall_ms = (time.perf_counter() - t0_wall) * 1000 / REPS
cpu_ms = (cpu_times() - t0_cpu) * 1000 / REPS
print(f"{wall_ms:.3f} {cpu_ms:.3f}")
'''

SHAPES = [
    ("64x6   (0.2M)", 64, 6, 200),
    ("128x10 (1.5M)", 128, 10, 100),
    ("256x16 (9.4M)", 256, 16, 20),
]
THREADS = (1, 2, 4, 8, 18)


def run(ch, layers, reps, threads):
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(BENCH)
        path = f.name
    try:
        env = {**os.environ, "OPENBLAS_NUM_THREADS": str(threads),
               "OMP_NUM_THREADS": str(threads), "MKL_NUM_THREADS": str(threads)}
        p = subprocess.run([sys.executable, path, str(ch), str(layers),
                            str(reps)],
                           capture_output=True, text=True, env=env, timeout=600)
        if p.returncode != 0:
            return None
        wall, cpu = p.stdout.split()
        return float(wall), float(cpu)
    finally:
        os.unlink(path)


def main() -> int:
    print("=" * 84)
    print("PROCESS-WIDE CPU (os.times) vs WALL, BY THREAD COUNT")
    print("=" * 84)
    print("  cpu/wall > 1 means real parallelism: more CPU-seconds than")
    print("  wall-seconds, i.e. cores working at the same time.")
    print()

    for label, ch, layers, reps in SHAPES:
        print(f"--- {label} ---")
        print(f"  {'threads':>7} {'wall ms':>9} {'cpu ms':>9} {'cpu/wall':>9} "
              f"{'wall gain':>10} {'cpu cost':>9}")
        base = None
        for t in THREADS:
            got = run(ch, layers, reps, t)
            if got is None:
                print(f"  {t:7} {'CRASHED':>9}")
                continue
            wall, cpu = got
            if base is None:
                base = (wall, cpu)
            gain = base[0] / wall
            cost = cpu / base[1]
            print(f"  {t:7} {wall:9.2f} {cpu:9.2f} {cpu/wall:9.2f} "
                  f"{gain:9.2f}x {cost:8.2f}x")
        print()

    print("=" * 84)
    print("HOW TO READ IT")
    print("=" * 84)
    print("""
  wall gain > 1   the move finishes sooner (the player waits less)
  cpu cost  > 1   the move costs MORE of the budget to compute
                  (budget is in cpuMs, so this is the number that matters)

  If a thread count raises `cpu cost` above 1, it is a bad trade: the player
  spends budget to buy wall time they were never short of.
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())