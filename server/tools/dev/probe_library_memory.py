"""What does each library actually cost, in RSS and in import CPU?

Rewritten after a first version measured imports that were not installed:
a failed `import` also costs time and memory, and reporting it as the
library's cost would be wrong.

Run in WSL.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import tempfile
import time

MODULES = ("numpy", "scipy", "torch", "onnxruntime")

#: One matrix multiply -- a realistic "the library is actually used" case,
#: as opposed to merely imported.
NUMPY_WORK = """
import numpy as np
a = np.random.rand(256, 256).astype(np.float32)
b = a @ a.T
print(float(b.sum()) % 15)
"""


def installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def subtree_rss_kb(root_pid: int) -> int:
    children: dict[int, list[int]] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            continue
        children.setdefault(ppid, []).append(int(entry))

    def rss(pid: int) -> int:
        try:
            with open(f"/proc/{pid}/status") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1])
        except (OSError, ValueError):
            pass
        return 0

    total, queue = 0, [root_pid]
    while queue:
        pid = queue.pop()
        total += rss(pid)
        queue.extend(children.get(pid, []))
    return total


def sample_peak(argv: list[str], runs: int = 3) -> tuple[float, float]:
    """(peak_mb, wall_ms) sampled at 10 ms, best of `runs`."""
    best_peak = 0.0
    best_wall = float("inf")
    for _ in range(runs):
        start = time.monotonic()
        proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        peak = 0
        while proc.poll() is None:
            peak = max(peak, subtree_rss_kb(proc.pid))
            time.sleep(0.0050)
        proc.wait()
        best_peak = max(best_peak, peak / 1024)
        best_wall = min(best_wall, (time.monotonic() - start) * 1000)
    return best_peak, best_wall


def compile_peak_pair(name: str, source: str, *flags: str,
                      includes: list[str] = ()) -> float:
    """Peak summed RSS while TWO compilers build `source` at once."""
    d = tempfile.mkdtemp()
    procs = []
    for i in range(2):
        path = os.path.join(d, f"{i}_{name}")
        with open(path, "w") as f:
            f.write(source)
        argv = ["g++", "-O2", "-std=c++17", *flags,
                *[f"-I{p}" for p in includes],
                "-o", os.path.join(d, f"o{i}"), path]
        procs.append(subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL))
    peak = 0
    while any(p.poll() is None for p in procs):
        peak = max(peak, sum(subtree_rss_kb(p.pid) for p in procs
                             if p.poll() is None))
        time.sleep(0.01)
    for p in procs:
        p.wait()
    return peak / 1024


EIGEN_BASIC = r"""
#include <Eigen/Dense>
#include <cstdio>
int main() {
    Eigen::MatrixXf a = Eigen::MatrixXf::Random(64, 64);
    Eigen::MatrixXf b = a * a.transpose();
    printf("move %d 7\n", (int)b.sum() % 15);
}
"""

EIGEN_FULL = r"""
#include <Eigen/Dense>
#include <Eigen/Sparse>
#include <cstdio>
int main() {
    Eigen::MatrixXd m = Eigen::MatrixXd::Random(128, 128);
    Eigen::MatrixXd inv = m.transpose() * m;
    Eigen::SparseMatrix<double> sp(256, 256);
    for (int i = 0; i < 256; ++i) {
        sp.insert(i, i) = 1.0;
        sp.insert(i, (i * 7) % 256) = 0.5;
    }
    Eigen::VectorXd v = Eigen::VectorXd::Ones(256);
    Eigen::VectorXd r = sp * v;
    printf("move %d 7\n", (int)(inv.sum() + r.sum()) % 15);
}
"""


def main() -> int:
    print("=" * 74)
    print("PYTHON: what each library costs, at import and while working")
    print("=" * 74)
    print("  (import cost is paid EVERY game by EVERY player that imports it;")
    print("   the CPU number comes out of the player's thinking budget)")
    print()

    bare_peak, bare_wall = sample_peak(
        ["python3", "-E", "-s", "-c", "pass"])
    print(f"  {'bare interpreter':28} peak {bare_peak:6.1f} MB   "
          f"wall {bare_wall:5.0f} ms")

    for module in MODULES:
        if not installed(module):
            print(f"  {module:28} NOT INSTALLED -- nothing measured")
            continue
        peak, wall = sample_peak(
            ["python3", "-E", "-s", "-c", f"import {module}"])
        print(f"  {'import ' + module:28} peak {peak:6.1f} MB "
              f"({peak - bare_peak:+5.1f})   wall {wall:5.0f} ms")

    print()
    if installed("numpy"):
        peak, wall = sample_peak(["python3", "-E", "-s", "-c", NUMPY_WORK])
        print(f"  {'numpy 256x256 matmul':28} peak {peak:6.1f} MB   "
              f"wall {wall:5.0f} ms")
    print()

    print("=" * 74)
    print("C++ HEADER LIBRARIES: two players building at once")
    print("=" * 74)
    print("  (header-only libraries are compiled, not linked: the cost")
    print("   lands on the BUILD, not on the running program)")
    print()

    cases = [
        ("<cstdio>", '#include <cstdio>\nint main(){}\n', []),
        ("<bits/stdc++.h>", '#include <bits/stdc++.h>\nint main(){}\n', []),
    ]

    eigen_dirs = [d for d in ("/usr/include/eigen3", "/usr/local/include/eigen3")
                  if os.path.isdir(d)]
    if eigen_dirs:
        inc = eigen_dirs[0]
        cases.append(("Eigen/Dense", EIGEN_BASIC, [inc]))
        cases.append(("Eigen Dense+Sparse", EIGEN_FULL, [inc]))
    else:
        print("  Eigen not installed -- apt install libeigen3-dev")

    results = {}
    for label, src, includes in cases:
        peak = compile_peak_pair("c.cpp", src, includes=includes)
        results[label] = peak
        print(f"  {label:28} two compilers {peak:6.1f} MB   "
              f"(one: {peak / 2:5.1f} MB)")

    print()
    print("=" * 74)
    print("WHAT THE PER-PLAYER LIMIT HAS TO HOLD")
    print("=" * 74)
    print("  per-player >= max(one compiler, one running program)")
    print("  totalMemoryMb >= 2 x per-player + judge (64 MB)")
    print()
    worst = max(results.values()) / 2
    print(f"  heaviest single compiler measured: {worst:.0f} MB")
    print()
    for per in (320, 384, 512, 640):
        mark = "ok" if per >= worst * 1.25 else "TIGHT"
        print(f"    per-player {per:4}  {mark:5}  "
              f"(headroom {per - worst:+5.0f} MB)  "
              f"-> totalMemoryMb >= {per * 2 + 64}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())