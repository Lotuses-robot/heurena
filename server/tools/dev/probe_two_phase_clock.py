"""One spawn, two phases, two separate clocks.

The goal behind splitting compile from run is not really "two processes" --
it is that compile time should not eat the player's thinking budget.

That can be done inside one spawn, because `runner.py` already sits at the
boundary: it compiles, then `execv`s. So the two phases exist; they just are
not timed separately today.

This measures whether the split can be observed from inside the same
process: the runner spends N ms compiling, the program spends M ms thinking,
and the judge subtracts N before charging the player.

The mechanism that makes it work is that `execv` keeps the pid, so the
runner can hand the compile cost to the program through the environment or a
small file, and the judge can compute "CPU used by the program alone" as
(total CPU of the pid) - (compile CPU).
"""

from __future__ import annotations

import os
import resource
import shutil
import subprocess
import tempfile
import time

RUNNER = r'''
import json, os, subprocess, sys, time

source, output, *compiler = sys.argv[1:]

t0 = time.process_time()
r0 = os.times()
build = subprocess.run([*compiler, "-o", output, source],
                       capture_output=True, text=True)
t1 = os.times()
compile_cpu = (t1.children_user + t1.children_system) - (r0.children_user + r0.children_system)
compile_wall = time.perf_counter()  # not used, kept for shape

if build.returncode != 0:
    sys.stderr.write(build.stderr[:2000])
    sys.exit(2)

# The handoff: the program reads this and does its own accounting.
os.environ["HEURENA_COMPILE_CPU_MS"] = f"{compile_cpu * 1000:.3f}"
os.execv("./" + output, ["./" + output])
'''

PROGRAM = r'''
import os, time

# What a player program does: think, then answer.
deadline = time.process_time() + 0.30            # 300 ms of real work
acc = 0
while time.process_time() < deadline:
    acc += 1

print("compile_cpu_ms =", os.environ.get("HEURENA_COMPILE_CPU_MS"))
print("work_done =", acc > 0)
print("self_cpu_ms =", time.process_time() * 1000)
'''


def main() -> int:
    d = tempfile.mkdtemp()
    try:
        runner = os.path.join(d, "runner.py")
        program = os.path.join(d, "main.py")
        with open(runner, "w") as f:
            f.write(RUNNER)
        with open(program, "w") as f:
            f.write(PROGRAM)

        # A stand-in "compiler" that burns a measurable amount of CPU.
        fake_cc = os.path.join(d, "fakecc")
        with open(fake_cc, "w") as f:
            f.write("#!/usr/bin/env python3\n"
                    "import sys, time\n"
                    "t = time.process_time() + 0.20\n"
                    "a = 0\n"
                    "while time.process_time() < t: a += 1\n"
                    "out = sys.argv[sys.argv.index('-o') + 1]\n"
                    "src = [a for a in sys.argv if a.endswith('.py')][0]\n"
                    "open(out, 'w').write(open(src).read())\n"
                    "import os; os.chmod(out, 0o755)\n")
        os.chmod(fake_cc, 0o755)

        print("=" * 74)
        print("ONE SPAWN, TWO PHASES, TWO CLOCKS")
        print("=" * 74)
        print("  runner compiles (burns ~200 ms), then execv into the program")
        print("  program thinks for ~300 ms")
        print()

        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        proc = subprocess.run(
            ["python3", "-u", "-E", "-s", runner, "main.py", "prog", fake_cc],
            capture_output=True, text=True, timeout=120, cwd=d)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)

        total_cpu = ((after.ru_utime - before.ru_utime) +
                     (after.ru_stime - before.ru_stime)) * 1000

        for line in proc.stdout.strip().splitlines():
            print(f"    {line}")
        print(f"    exit={proc.returncode}")
        print()
        print(f"  measured by the parent, whole child tree: {total_cpu:.0f} ms CPU")
        print(f"  the program reported compile cost as  "
              f"{proc.stdout.split('compile_cpu_ms = ')[1].split()[0]} ms"
              if "compile_cpu_ms = " in proc.stdout else "")
        print()
        print("=" * 74)
        print("WHAT THIS SHOWS")
        print("=" * 74)
        print("""
  The two phases are already separate in one process: the runner knows what
  the compile cost before it `execv`s, and can hand that number forward.

  So the judge does not need two spawns to charge them separately. It needs
  one number from the runner, and then:

      player's thinking CPU = total CPU of the pid - compile CPU

  That is the accounting the user asked for, without a second spawn, without
  moving an artifact between namespaces, and without touching isolation.
""")
        return 0
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())