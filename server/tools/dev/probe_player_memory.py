"""What memory does a player actually need? Compile peak and run peak.

`languages.py` currently hard-codes `memMb >= 512` for compiled languages,
justified by one measured number (185 MB for a `<bits/stdc++.h>` build) and a
guess ("256 MB leaves almost nothing for the program itself").

That guess is wrong on its own terms: the compiler is `execv`'d away, so the
compile peak and the run peak never coexist. The limit only has to cover the
larger of the two, not their sum.

This measures both, for realistic submissions rather than trivial ones:

  compile: minimal / bits / bits + templates / a 2000-line source
  run:     the demo, and a search AI holding a transposition table

Run in WSL:

    python3 probe_player_memory.py
"""

from __future__ import annotations

import os
import resource
import subprocess
import tempfile

MB = 1024 * 1024

# ── what gets compiled ──────────────────────────────────────────────────────

MINIMAL_C = '#include <stdio.h>\nint main(){printf("move 7 7\\n");}\n'
MINIMAL_CPP = '#include <cstdio>\nint main(){printf("move 7 7\\n");}\n'

BITS_CPP = (
    '#include <bits/stdc++.h>\n'
    'int main(){std::cout<<"move 7 7"<<"\\n";}\n'
)

#: `<bits/stdc++.h>` plus real template instantiation -- what a player who
#: uses `std::map`, `std::sort`, `std::array` and a generic search gets.
TEMPLATE_CPP = r"""
#include <bits/stdc++.h>
using namespace std;

template <typename T, int N>
struct Table {
    array<array<T, N>, N> cells{};
    T &at(int r, int c) { return cells[r][c]; }
};

template <typename F>
long long fold(int n, F f) {
    long long acc = 0;
    for (int i = 0; i < n; ++i) acc += f(i);
    return acc;
}

int main() {
    Table<int, 15> board;
    vector<pair<int,int>> moves;
    map<long long, int> seen;
    for (int i = 0; i < 200; ++i) {
        board.at(i % 15, (i * 7) % 15) = i;
        moves.emplace_back(i % 15, (i * 3) % 15);
        seen[fold(1000, [i](int k) { return (long long)k * i; })] = i;
    }
    sort(moves.begin(), moves.end());
    cout << "move 7 7" << "\n";
}
"""

#: A source file big enough that the compiler's own data structures grow:
#: ~2000 generated functions. A player porting a whole engine looks like this.
def big_source() -> str:
    funcs = "\n".join(
        f"static int f{i}(int x) {{ return x * {i} + {i % 7}; }}" for i in range(2000)
    )
    calls = " + ".join(f"f{i}(i)" for i in range(0, 2000, 10))
    return (
        "#include <cstdio>\n"
        + funcs
        + "\nint main(){ volatile int s = " + calls
        + '; printf("move %d 7\\n", s % 15); }\n'
    )


# ── what runs ───────────────────────────────────────────────────────────────

#: A C++ player holding a transposition table: the memory a real search AI
#: spends. 2^20 entries x 24 bytes = 24 MB, plus a move-ordering table.
SEARCH_CPP = r"""
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <unordered_map>

static const int SIZE = 15;

struct Entry { long long key; int depth, score, move; };
static Entry *TT;

int main() {
    const size_t ENTRIES = size_t(1) << 20;          // ~1M entries
    TT = (Entry *)calloc(ENTRIES, sizeof(Entry));
    if (!TT) return 4;
    for (size_t i = 0; i < ENTRIES; ++i) {
        TT[i].key = (long long)i * 2654435761u;
        TT[i].score = (int)(i % 1000);
    }
    std::unordered_map<long long, int> book;
    for (int i = 0; i < 200000; ++i) book[(long long)i * 7919] = i;

    char line[128];
    if (!fgets(line, sizeof line, stdin)) return 0;
    while (fgets(line, sizeof line, stdin)) {
        if (strncmp(line, "end", 3) == 0) return 0;
        if (strncmp(line, "move", 4) == 0) {
            printf("move 7 7\n");
            fflush(stdout);
        }
    }
    return 0;
}
"""

#: A Python player with a numpy-sized working set, modelled without numpy
#: (the sandbox has none): a list of 2.5M floats is ~20 MB of payload and
#: ~80 MB of CPython objects -- the same working set a small network needs.
PY_SEARCH = """
import sys
table = [0.0] * 2_500_000          # the model's weights, as Python floats
line = sys.stdin.readline()
while True:
    line = sys.stdin.readline()
    if not line or line.startswith("end"):
        break
    if line.startswith("move"):
        print("move 7 7", flush=True)
"""

# ── measurement ─────────────────────────────────────────────────────────────


def peak_of(argv: list[str], *, stdin_text: str = "", cwd: str | None = None,
            env: dict | None = None) -> tuple[float, float]:
    """(cpu_ms, peak_mb) for one child, measured in a fresh fork.

    `RUSAGE_CHILDREN` is sticky across reaps, so the measurement has to happen
    in a process that has reaped nothing yet.
    """
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read_fd)
        try:
            t0 = resource.getrusage(resource.RUSAGE_SELF)
            subprocess.run(argv, input=stdin_text.encode(),
                           capture_output=True, cwd=cwd, env=env, timeout=120)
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


def measure_compile(name: str, source: str, compiler: str, *flags: str,
                    runs: int = 3) -> tuple[float, float]:
    peaks = []
    cpus = []
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, name)
        with open(path, "w") as f:
            f.write(source)
        out = os.path.join(d, "prog")
        for _ in range(runs):
            cpu, peak = peak_of([compiler, *flags, "-o", out, path])
            cpus.append(cpu)
            peaks.append(peak)
    return max(cpus), max(peaks)


def measure_run(argv: list[str], stdin_text: str) -> tuple[float, float]:
    return peak_of(argv, stdin_text=stdin_text)


def main() -> int:
    print("=" * 74)
    print("COMPILE PEAK (compiler runs inside the player's own cage)")
    print("=" * 74)
    compile_cases = [
        ("c   minimal", "m.c", MINIMAL_C, "gcc", "-O2", "-std=c17"),
        ("cpp minimal", "m.cpp", MINIMAL_CPP, "g++", "-O2", "-std=c++17"),
        ("cpp <bits>", "b.cpp", BITS_CPP, "g++", "-O2", "-std=c++17"),
        ("cpp <bits>+tmpl", "t.cpp", TEMPLATE_CPP, "g++", "-O2", "-std=c++17"),
        ("cpp 2000 lines", "big.cpp", big_source(), "g++", "-O2", "-std=c++17"),
    ]
    compile_results = {}
    for label, name, src, compiler, *flags in compile_cases:
        cpu, peak = measure_compile(name, src, compiler, *flags)
        compile_results[label] = (cpu, peak)
        print(f"  {label:18} cpu={cpu:7.0f} ms   peak={peak:6.1f} MB")

    print()
    print("=" * 74)
    print("RUN PEAK (what the program itself needs)")
    print("=" * 74)
    run_results = {}
    with tempfile.TemporaryDirectory() as d:
        cpp_src = os.path.join(d, "s.cpp")
        with open(cpp_src, "w") as f:
            f.write(SEARCH_CPP)
        cpp_bin = os.path.join(d, "s")
        subprocess.run(["g++", "-O2", "-std=c++17", "-o", cpp_bin, cpp_src],
                       check=True, capture_output=True)
        cpu, peak = measure_run([cpp_bin], "start black 1\nmove 7 7\nmove 7 8\nend\n")
        run_results["cpp + 24MB TT + map"] = (cpu, peak)
        print(f"  {'cpp + 24MB table':18} cpu={cpu:7.0f} ms   peak={peak:6.1f} MB")

        py_src = os.path.join(d, "s.py")
        with open(py_src, "w") as f:
            f.write(PY_SEARCH)
        cpu, peak = measure_run(["python3", "-u", "-E", "-S", py_src],
                                "start black 1\nmove 7 7\nmove 7 8\nend\n")
        run_results["python + 2.5M floats"] = (cpu, peak)
        print(f"  {'python + 2.5M floats':18} cpu={cpu:7.0f} ms   peak={peak:6.1f} MB")

    print()
    print("=" * 74)
    print("A PLAYER'S LIMIT IS max(compile peak, run peak) -- NOT the sum")
    print("=" * 74)
    print("  the runner `execv`s into the program, so the compiler is gone")
    print("  by the time the program allocates. One number covers both.")
    print()

    worst_compile = max(p for _, p in compile_results.values())
    print(f"  worst compile peak measured : {worst_compile:.0f} MB")
    print(f"  heaviest realistic run peak : "
          f"{max(p for _, p in run_results.values()):.0f} MB")
    print()
    for budget in (256, 384, 512, 768):
        ok = "fits" if budget >= worst_compile else "**compile OOM**"
        print(f"  per-player {budget:4} MB -> compile {ok:16} "
              f"runtime headroom {budget - worst_compile:5.0f} MB")

    print()
    print("=" * 74)
    print("EVALUATION TOTALS a pack must declare")
    print("=" * 74)
    JUDGE = 64
    for per in (256, 384, 512):
        two = per * 2
        print(f"  per-player {per:4} -> two players {two:4} + judge {JUDGE}"
              f" = {two + JUDGE:5} MB totalMemoryMb minimum")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())