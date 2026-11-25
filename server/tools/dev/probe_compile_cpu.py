"""How much of a player's CPU budget does compiling cost?

The statement says "每方 10 秒 CPU 时间，整局累计". Compilation runs inside the
same cage, so it is paid from that budget. A `<bits/stdc++.h>` build is the
worst realistic case; `<cstdio>` is the best. Both are measured here on the
deployment host, so the numbers are the ones a player would see.

Run in WSL:

    python3 probe_compile_cpu.py
"""

from __future__ import annotations

import os
import resource
import subprocess
import tempfile

SOURCES = {
    "cpp + <bits/stdc++.h>": (
        "bench.cpp", "g++", "-O2", "-std=c++17",
        '#include <bits/stdc++.h>\n'
        'int main(){std::cout<<"move 7 7" << "\\n";}\n'),
    "cpp + <cstdio>": (
        "small.cpp", "g++", "-O2", "-std=c++17",
        '#include <cstdio>\nint main(){printf("x");}\n'),
    "c  + <stdio.h>": (
        "c.c", "gcc", "-O2", "-std=c17",
        '#include <stdio.h>\nint main(){printf("x");}\n'),
}

#: The budgets the two packs declare today.
BUDGETS = {"gomoku": 10_000, "gomoku-reverse": 5_000}


def measure(name: str, source: str, compiler: str, *flags: str,
            runs: int = 5) -> dict:
    with tempfile.TemporaryDirectory() as d:
        # The suffix decides the language g++ assumes; without it the file
        # is passed to the linker and the build fails.
        path = os.path.join(d, name)
        with open(path, "w") as f:
            f.write(source)
        out = os.path.join(d, "prog")

        cpu_times, walls, peaks = [], [], []
        for _ in range(runs):
            # `RUSAGE_CHILDREN` is the max over *all* reaped children, so it
            # only ever grows. Measure the peak in a forked child that has
            # reaped nothing, otherwise the small builds inherit the big
            # build's high-water mark.
            read_fd, write_fd = os.pipe()
            pid = os.fork()
            if pid == 0:
                os.close(read_fd)
                try:
                    t0 = resource.getrusage(resource.RUSAGE_SELF)
                    subprocess.run([compiler, *flags, "-o", out, path],
                                   check=True, capture_output=True)
                    t1 = resource.getrusage(resource.RUSAGE_CHILDREN)
                    cpu = (t1.ru_utime - t0.ru_utime) + \
                          (t1.ru_stime - t0.ru_stime)
                    os.write(write_fd, f"{cpu} {t1.ru_maxrss}".encode())
                finally:
                    os._exit(0)
            os.close(write_fd)
            with os.fdopen(read_fd, "rb") as f:
                data = f.read()
            os.waitpid(pid, 0)
            cpu, peak = (float(x) for x in data.split())
            cpu_times.append(cpu)
            peaks.append(peak)

        return {
            "cpu_ms": sum(cpu_times) / runs * 1000,
            "mem_peak_mb": max(peaks) / 1024,
        }


def main() -> int:
    print("=" * 74)
    print("What a build costs, measured on the deployment host")
    print("=" * 74)
    print("  (5 runs each, child CPU from getrusage, wall not counted)")
    print()

    results = {}
    for label, (name, compiler, *rest) in SOURCES.items():
        flags = rest[:-1]
        source = rest[-1]
        m = measure(name, source, compiler, *flags)
        results[label] = m
        print(f"  {label:24} cpu={m['cpu_ms']:7.0f} ms   "
              f"peak={m['mem_peak_mb']:6.0f} MB")

    print()
    print("=" * 74)
    print("As a fraction of the player's CPU budget")
    print("=" * 74)
    print(f"  {'':26} " + "".join(f"{p:>16}" for p in BUDGETS))
    for label, m in results.items():
        row = f"  {label:26} "
        for pack, budget in BUDGETS.items():
            pct = m["cpu_ms"] / budget * 100
            row += f"{m['cpu_ms']:7.0f}/{budget:<6} {pct:5.1f}%"
        print(row)

    print()
    print("=" * 74)
    print("What it leaves")
    print("=" * 74)
    worst = results["cpp + <bits/stdc++.h>"]["cpu_ms"]
    for pack, budget in BUDGETS.items():
        left = budget - worst
        print(f"  {pack:16} worst-case build leaves {left:6.0f} ms "
              f"of {budget} ms for actually playing ({left / budget * 100:.0f}%)")
    print()
    print("  A game is up to 225 moves, and one evaluation is one game --")
    print("  every game rebuilds both players from source, so the build is")
    print("  paid ten times per match, not once.")
    print(f"  At the reverse pack's 5 s budget a <bits/stdc++.h> build leaves")
    print(f"  {(5000 - worst) / 225:.2f} ms per move; at gomoku's 10 s it leaves "
          f"{(10000 - worst) / 225:.2f} ms per move.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())