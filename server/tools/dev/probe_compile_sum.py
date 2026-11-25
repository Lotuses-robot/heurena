"""The evaluation's memory peak with two compilers running at once.

`ru_maxrss` from `RUSAGE_CHILDREN` is the *largest single child*, not the sum
of concurrent children -- so it reports 183 MB whether one compiler runs or
two. That is the wrong number: the cgroup's `memory.peak` is what OOMs.

This measures the right thing two ways, because both have to agree:

  1. sample `/proc/<pid>/status:VmRSS` for every live compiler, summed, at
     10 ms resolution;
  2. run the same builds inside a real cgroup v2 and read `memory.peak`.

Run in WSL as root (cgroup v2 delegation needed for the second half):

    python3 probe_compile_sum.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time

BITS = '#include <bits/stdc++.h>\nint main(){std::cout<<"move 7 7"<<"\\n";}\n'

TEMPLATE = r"""
#include <bits/stdc++.h>
using namespace std;
template <typename T, int N>
struct Table { array<array<T,N>,N> c{}; T& at(int r,int k){return c[r][k];} };
template <typename F>
long long fold(int n, F f){long long a=0;for(int i=0;i<n;++i)a+=f(i);return a;}
int main(){
  Table<int,15> b; vector<pair<int,int>> m; map<long long,int> s;
  for(int i=0;i<200;++i){
    b.at(i%15,(i*7)%15)=i; m.emplace_back(i%15,(i*3)%15);
    s[fold(1000,[i](int k){return (long long)k*i;})]=i;
  }
  sort(m.begin(),m.end()); cout<<"move 7 7"<<"\n";
}
"""

MINIMAL = '#include <cstdio>\nint main(){}\n'


def rss_kb(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return 0


def subtree_rss_kb(root_pid: int) -> int:
    """VmRSS summed over a process and all its descendants."""
    children: dict[int, list[int]] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat") as f:
                fields = f.read().rsplit(")", 1)[1].split()
            ppid = int(fields[1])
        except (OSError, IndexError, ValueError):
            continue
        children.setdefault(ppid, []).append(int(entry))

    total = 0
    queue = [root_pid]
    while queue:
        pid = queue.pop()
        total += rss_kb(pid)
        queue.extend(children.get(pid, []))
    return total


def compile_two(srcs: list[str], *, sample: bool = True) -> tuple[float, int]:
    """Build every source at once; return (seconds, peak summed RSS in KB)."""
    d = tempfile.mkdtemp()
    procs = []
    for i, src in enumerate(srcs):
        path = os.path.join(d, f"p{i}.cpp")
        with open(path, "w") as f:
            f.write(src)
        procs.append(subprocess.Popen(
            ["g++", "-O2", "-std=c++17", "-o", os.path.join(d, f"o{i}"), path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

    start = time.monotonic()
    peak = 0
    while any(p.poll() is None for p in procs):
        if sample:
            peak = max(peak, sum(subtree_rss_kb(p.pid) for p in procs
                                 if p.poll() is None))
        time.sleep(0.01)
    for p in procs:
        p.wait()
    return time.monotonic() - start, peak


def cgroup_peak(srcs: list[str]) -> int | None:
    """The same builds inside a real cgroup v2; `memory.peak` in KB."""
    root = "/sys/fs/cgroup"
    name = f"heurena-probe-{os.getpid()}"
    leaf = os.path.join(root, name)
    try:
        os.makedirs(leaf, exist_ok=True)
        with open(os.path.join(leaf, "memory.peak"), "w") as f:
            f.write("0")                       # reset, if supported
    except OSError as e:
        print(f"  (cgroup not usable here: {e})")
        return None

    d = tempfile.mkdtemp()
    procs = []
    for i, src in enumerate(srcs):
        path = os.path.join(d, f"p{i}.cpp")
        with open(path, "w") as f:
            f.write(src)
        procs.append(subprocess.Popen(
            ["g++", "-O2", "-std=c++17", "-o", os.path.join(d, f"o{i}"), path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    for p in procs:
        p.wait()

    try:
        with open(os.path.join(leaf, "memory.peak")) as f:
            peak_kb = int(f.read().strip())
    finally:
        try:
            os.rmdir(leaf)
        except OSError:
            pass
    return peak_kb


def main() -> int:
    cases = [
        ("2x <bits>", [BITS, BITS]),
        ("2x <bits> + templates", [TEMPLATE, TEMPLATE]),
        ("1x <bits> + 1x minimal", [BITS, MINIMAL]),
        ("2x minimal", [MINIMAL, MINIMAL]),
    ]

    print("=" * 70)
    print("SUMMED RSS of concurrent compilers (10 ms sampling)")
    print("=" * 70)
    worst = 0
    for label, srcs in cases:
        seconds, peak_kb = compile_two(srcs)
        mb = peak_kb / 1024
        worst = max(worst, peak_kb)
        print(f"  {label:24} {seconds:5.2f} s   peak sum={mb:6.1f} MB")

    print()
    print("=" * 70)
    print("CGROUP memory.peak for the same builds")
    print("=" * 70)
    for label, srcs in cases:
        peak_kb = cgroup_peak(srcs)
        if peak_kb is None:
            break
        print(f"  {label:24} memory.peak={peak_kb / 1024:6.1f} MB")

    print()
    print("=" * 70)
    print(f"WORST simultaneous build: {worst / 1024:.0f} MB")
    print("=" * 70)
    print("  This is the floor for a compiled player's per-player `memMb`:")
    print("  below it, the evaluation OOMs while building, before a move.")
    for per in (256, 320, 384, 512):
        pair = per * 2
        print(f"  per-player {per:4} -> pair {pair:4} + judge 64 "
              f"= {pair + 64:5} MB totalMemoryMb")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())