"""Is 256 MB enough for the worst C++ a player might submit?

A contestant porting an engine can produce template-heavy code that makes
cc1plus's working set larger than a `<bits/stdc++.h>` hello-world. If the
per-player limit is set to 256, those submissions must still build.

Cases, roughly in the order a real submission escalates:

  * two players building at once (the judge spawns both before either plays)
  * one test with forced template instantiation depth
  * a large generated switch, which stresses the optimiser
  * many string literals and static tables, which stress the object writer

Run in WSL:

    python3 probe_compile_worst.py
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time

# ── sources ─────────────────────────────────────────────────────────────────

#: Deep template recursion: 500 nested instantiations.
DEEP = """
#include <cstdio>
template <int N> struct F { static const long long v = F<N-1>::v + F<N-2>::v; };
template <> struct F<0> { static const long long v = 0; };
template <> struct F<1> { static const long long v = 1; };
int main(){ printf("move %lld 7\\n", F<500>::v % 15); }
"""

#: A large switch: the optimiser builds a decision tree.
def big_switch() -> str:
    cases = "\n".join(f'        case {i}: return {i * 7919 % 100003};' for i in range(3000))
    return (
        "#include <cstdio>\n"
        "static int pick(int x) {\n    switch (x) {\n"
        + cases
        + "\n        default: return 0;\n    }\n}\n"
        "int main(){ printf(\"move %d 7\\n\", pick(1500) % 15); }\n"
    )

#: Many static tables: each one is an object the compiler has to emit.
def big_data() -> str:
    tables = "\n".join(
        f"static const int t{i}[512] = {{"
        + ",".join(str((i * j) % 97) for j in range(512))
        + "};"
        for i in range(40)
    )
    use = " + ".join(f"t{i}[i % 512]" for i in range(40))
    return (
        "#include <cstdio>\n" + tables
        + f"\nint main(){{ printf(\"move %d 7\\n\", ({use}) % 15); }}\n"
    )

#: `<bits/stdc++.h>` plus every heavyweight STL facility at once.
HEAVY_STL = r"""
#include <bits/stdc++.h>
using namespace std;

int main() {
    vector<vector<int>> g(1000, vector<int>(1000, 0));
    map<string, vector<pair<int,int>>> index;
    unordered_map<long long, set<int>> seen;
    priority_queue<pair<int,int>> pq;
    deque<array<int,4>> dq;
    function<int(int,int)> rec = [&](int a, int b) { return a + b; };

    for (int i = 0; i < 1000; ++i)
        for (int j = 0; j < 1000; j += 97)
            g[i][j] = rec(i, j);

    index["x"].emplace_back(1, 2);
    seen[42].insert(7);
    pq.emplace(1, 2);
    dq.push_back({1,2,3,4});

    stringstream ss;
    ss << g[0][0] << index.size() << seen.size() << pq.size() << dq.size();
    cout << "move " << ss.str().size() % 15 << " 7" << "\n";
}
"""

#: Twenty translation units' worth in one file -- what a ported engine looks
#: like: a few thousand lines of ordinary C++ with the whole STL in use.
def ported_engine() -> str:
    body = []
    for k in range(120):
        body.append(f"""
namespace mod{k} {{
    struct State {{ int board[225]; int score; }};
    static inline int eval_{k}(const State &s) {{
        int acc = 0;
        for (int i = 0; i < 225; ++i) acc += s.board[i] * {k + 1};
        return acc % 1000;
    }}
    static inline void step_{k}(State &s) {{
        for (int i = 0; i < 225; i += 3) s.board[i] = (s.board[i] + {k}) % 7;
    }}
}}""")
    calls = " ".join(f"mod{k}::step_{k}(st); acc += mod{k}::eval_{k}(st);"
                     for k in range(120))
    return (
        "#include <bits/stdc++.h>\nusing namespace std;\n"
        + "\n".join(body)
        + "\nint main(){ struct { int board[225]; int score; } st{};"
        + " long long acc = 0;\n" + calls
        + "\n printf(\"move %d 7\\n\", (int)(acc % 15)); }\n"
    )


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


def build_parallel(sources: list[tuple[str, str]]) -> tuple[float, int]:
    """(seconds, peak summed RSS KB) building every (name, source) at once."""
    d = tempfile.mkdtemp()
    procs = []
    for i, (name, src) in enumerate(sources):
        path = os.path.join(d, f"{i}_{name}")
        with open(path, "w") as f:
            f.write(src)
        procs.append(subprocess.Popen(
            ["g++", "-O2", "-std=c++17", "-o", os.path.join(d, f"o{i}"), path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

    start = time.monotonic()
    peak = 0
    while any(p.poll() is None for p in procs):
        peak = max(peak, sum(subtree_rss_kb(p.pid) for p in procs
                             if p.poll() is None))
        time.sleep(0.01)
    for p in procs:
        p.wait()
    return time.monotonic() - start, peak


def main() -> int:
    cases = [
        ("2x deep templates", [("deep.cpp", DEEP), ("deep.cpp", DEEP)]),
        ("2x big switch", [("sw.cpp", big_switch()), ("sw.cpp", big_switch())]),
        ("2x big data", [("d.cpp", big_data()), ("d.cpp", big_data())]),
        ("2x heavy STL", [("h.cpp", HEAVY_STL), ("h.cpp", HEAVY_STL)]),
        ("2x ported engine", [("e.cpp", ported_engine()),
                              ("e.cpp", ported_engine())]),
    ]

    print("=" * 72)
    print("WORST-CASE TWO-PLAYER BUILDS (summed RSS, 10 ms sampling)")
    print("=" * 72)
    worst = (0, "")
    for label, sources in cases:
        seconds, peak_kb = build_parallel(sources)
        mb = peak_kb / 1024
        if peak_kb > worst[0]:
            worst = (peak_kb, label)
        mark = "" if mb < 512 else "   <-- over 512!"
        print(f"  {label:20} {seconds:5.2f} s   peak sum={mb:6.1f} MB{mark}")

    peak = worst[0] / 1024
    print()
    print("=" * 72)
    print(f"WORST: {worst[1]} at {peak:.0f} MB for both players together")
    print("=" * 72)
    print("  Each player's own leaf must hold one compiler; the evaluation")
    print("  must hold both. So:")
    print()
    per_needed = peak / 2
    print(f"    per-player  >= {per_needed:.0f} MB   (one compiler)")
    print(f"    totalMemoryMb >= {peak:.0f} + judge overhead")
    print()
    for per in (256, 320, 384, 512):
        ok = "ok " if per >= per_needed * 1.2 else "TIGHT"
        print(f"    per-player {per:4}  {ok}  "
              f"(headroom over one compiler: {per - per_needed:+.0f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())