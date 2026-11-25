"""Two players compile at the same time. What is the evaluation's peak?

`judge.py` spawns both sides before either plays, so their compilers overlap.
Measuring one compile at a time understates the evaluation's real peak: if
each build peaks at 200 MB, two at once inside one cgroup is what the budget
actually has to hold.

Run in WSL:

    python3 probe_compile_parallel.py
"""

from __future__ import annotations

import os
import resource
import subprocess
import tempfile
import threading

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


def _build(path: str, out: str) -> None:
    subprocess.run(["g++", "-O2", "-std=c++17", "-o", out, path],
                   check=True, capture_output=True)


def peak_parallel(sources: list[str]) -> tuple[float, float]:
    """(cpu_ms, peak_mb) while building every source simultaneously."""
    d = tempfile.mkdtemp()
    jobs = []
    for i, src in enumerate(sources):
        path = os.path.join(d, f"p{i}.cpp")
        with open(path, "w") as f:
            f.write(src)
        jobs.append((path, os.path.join(d, f"o{i}")))

    # A fork that has reaped nothing gives an honest RUSAGE_CHILDREN peak.
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read_fd)
        try:
            t0 = resource.getrusage(resource.RUSAGE_SELF)
            threads = [threading.Thread(target=_build, args=job) for job in jobs]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            t1 = resource.getrusage(resource.RUSAGE_CHILDREN)
            cpu = (t1.ru_utime - t0.ru_utime) + (t1.ru_stime - t0.ru_stime)
            os.write(write_fd, f"{cpu} {t1.ru_maxrss}".encode())
        finally:
            os._exit(0)
    os.close(write_fd)
    with os.fdopen(read_fd, "rb") as f:
        data = f.read()
    os.waitpid(pid, 0)
    cpu, peak = (float(x) for x in data.split())
    return cpu * 1000, peak / 1024


def main() -> int:
    print("=" * 68)
    print("TWO PLAYERS BUILDING AT ONCE (what `judge.py` actually does)")
    print("=" * 68)
    cases = [
        ("2x <bits>", [BITS, BITS]),
        ("2x <bits>+template", [TEMPLATE, TEMPLATE]),
        ("one <bits> + one minimal", [BITS, MINIMAL]),
        ("2x minimal", [MINIMAL, MINIMAL]),
    ]
    models = {}
    for label, sources in cases:
        cpu, peak = peak_parallel(sources)
        models[label] = peak
        print(f"  {label:26} cpu={cpu:7.0f} ms   peak={peak:6.1f} MB")

    worst = max(models.values())
    print()
    print("=" * 68)
    print(f"worst simultaneous build peak: {worst:.0f} MB")
    print("=" * 68)
    print("  A per-player `memMb` below this can OOM the evaluation at")
    print("  spawn time -- before either player has played a move.")
    print()
    for per in (192, 256, 320, 384, 512):
        # Each player's leaf is capped at `per`; the pair is what the
        # evaluation holds, so the pair must fit inside totalMemoryMb.
        print(f"  per-player {per:4} MB -> pair {per * 2:4} MB "
              f"(+ judge 64 = {per * 2 + 64:5} MB totalMemoryMb)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())