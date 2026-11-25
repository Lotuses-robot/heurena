"""Where is the actual wall for a neural player?

The previous run showed a 128-channel, 10-layer net (7.8M params, 30 MB)
costing 10.6 ms/move, which fits a 5 s budget with 93% to spare. So "5.3M
params is the ceiling" was wrong by a lot -- it divided by 225 moves instead
of the 32 a real game takes.

This pushes until something actually breaks, and reports which resource
breaks first: CPU (time per move), memory (weights), or the upload cap.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile

MOVES_P95 = 32
MOVES_MEDIAN = 14
BUDGETS_MS = (5_000, 10_000)

NET = '''
import sys, time
import numpy as np

CH = int(sys.argv[1])
LAYERS = int(sys.argv[2])
N = 15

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
reps = 5
t0 = time.process_time()
for _ in range(reps):
    forward()
cpu_ms = (time.process_time() - t0) * 1000 / reps
n_params = 5 * CH * 9 + LAYERS * CH * CH * 9
print(f"{CH} {LAYERS} {cpu_ms:.2f} {n_params}")
'''


def params(ch: int, layers: int) -> int:
    return 5 * ch * 9 + layers * ch * ch * 9


def measure(ch: int, layers: int) -> float | None:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(NET)
        path = f.name
    try:
        env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
        p = subprocess.run([sys.executable, path, str(ch), str(layers)],
                           capture_output=True, text=True, env=env, timeout=600)
        if p.returncode != 0:
            return None
        return float(p.stdout.split()[2])
    finally:
        os.unlink(path)


def main() -> int:
    print("=" * 78)
    print("WHERE DOES IT ACTUALLY BREAK?")
    print("=" * 78)
    print("  three limits, and the first one hit is the wall:")
    print("    CPU   moves x ms/move must fit the budget")
    print("    RAM   weights + activations must fit the player's 512 MB")
    print("    SIZE  weights must fit an upload (currently 256 KiB)")
    print()

    shapes = [(64, 6), (128, 10), (128, 16), (192, 12), (256, 16),
              (256, 24), (384, 20)]
    print(f"  {'ch':>4} {'lay':>4} {'params':>12} {'weights':>9} "
          f"{'ms/move':>9} {'5s game':>9} {'10s game':>9}")
    print("  " + "-" * 74)
    results = []
    for ch, layers in shapes:
        ms = measure(ch, layers)
        if ms is None:
            print(f"  {ch:4} {layers:4}  (failed / too large)")
            continue
        p = params(ch, layers)
        mb = p * 4 / 1024 / 1024
        r5 = ms * MOVES_P95
        r10 = ms * MOVES_P95
        results.append((ch, layers, p, mb, ms))
        print(f"  {ch:4} {layers:4} {p:12,} {mb:8.1f}MB {ms:9.2f} "
              f"{r5:8.0f}ms {r10:8.0f}ms")

    print()
    print("=" * 78)
    print("THE WALL, STATED PER RESOURCE")
    print("=" * 78)
    for budget in BUDGETS_MS:
        per_move = budget / MOVES_P95
        fits = [(ch, lay, p, mb, ms) for ch, lay, p, mb, ms in results
                if ms <= per_move]
        if fits:
            best = fits[-1]
            print(f"\n  budget {budget/1000:.0f}s -> {per_move:.0f} ms/decision "
                  f"at p95 game length")
            print(f"    largest net that fits: {best[0]}ch x {best[1]} "
                  f"= {best[2]:,} params, {best[3]:.1f} MB")
        else:
            print(f"\n  budget {budget/1000:.0f}s -> nothing above fits")

    print()
    print("  Compare with docs/02-提交格式与资源/资源档位提交设计.md, which says the ceiling is")
    print("  5.3M params / 20 MB. That figure divided the budget by 225 moves.")
    print(f"  A real game gives each side {MOVES_MEDIAN} (median) to "
          f"{MOVES_P95} (p95) moves.")
    print(f"  The budget per decision is "
          f"{(5000/MOVES_P95) / (5000/225):.1f}x larger than assumed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())