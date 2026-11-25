"""Does isolate give two different permission sets in one box?

isolate's `--dir` options are `rw`, `noexec`, `norec`, `dev`, `fs`, `tmp`.
**There is no `ro`** -- read-only is the default, and `rw` is the opt-in.
That inverts the syntax from what a first guess would write.

So the two phases are:

    compile   --dir=box=.:rw          box writable, g++ can write ./prog
    run       (no dir rule at all)    box is the default, which is read-only

Measured here, including the attack that mode bits would allow: a directory
the player creates during the compile phase, and whether writes inside it are
still denied at run time.

Run as root in WSL.
"""

from __future__ import annotations

import os
import subprocess
import sys

BOX = 25

MAIN_C = r'''
#include <cstdio>
int main() { printf("program ran\n"); return 0; }
'''

WANDER_C = r'''
#include <cstdio>
#include <sys/stat.h>

int main(void) {
    FILE *f;
    f = fopen("main.cpp", "r");
    printf("read main.cpp : %s\n", f ? "ok" : "denied");
    if (f) fclose(f);

    f = fopen("scratch", "w");
    printf("write in box  : %s\n", f ? "ALLOWED" : "denied");
    if (f) fclose(f);

    printf("mkdir in box  : %s\n",
           mkdir("sub", 0755) == 0 ? "ALLOWED" : "denied");

    f = fopen("sneaky/x", "w");
    printf("write sneaky/ : %s\n", f ? "ALLOWED" : "denied");
    if (f) fclose(f);

    printf("exec /bin/true: %s\n",
           system("/bin/true") == 0 ? "ALLOWED" : "denied");

    fflush(stdout);
    return 0;
}
'''


def iso(*args: str, box: int = BOX) -> subprocess.CompletedProcess:
    return subprocess.run(["isolate", f"--box-id={box}", *args],
                          capture_output=True, text=True)


def main() -> int:
    iso("--cleanup")
    res = iso("--cg", "--init")
    if res.returncode != 0:
        print("init failed:", res.stdout, res.stderr)
        return 1
    root = res.stdout.strip()
    box = os.path.join(root, "box")
    try:
        with open(os.path.join(box, "main.cpp"), "w") as f:
            f.write(MAIN_C)
        with open(os.path.join(box, "wander.c"), "w") as f:
            f.write(WANDER_C)

        print("=" * 74)
        print("PHASE 1 -- COMPILE: box read-write, generous limits")
        print("=" * 74)

        r = iso("--cg", "--run", "--cg-mem=4194304", "--processes=64", "--time=60",
                "--dir=box=./box:rw",
                "--", "/usr/bin/g++", "-O2", "-std=c++17", "main.cpp",
                "-o", "prog")
        print(f"  g++ main.cpp  exit={r.returncode}"
              + (f"  {r.stderr.strip().splitlines()[0]}" if r.stderr.strip()
                 and r.returncode else ""))

        r = iso("--cg", "--run", "--cg-mem=4194304", "--processes=64", "--time=60",
                "--dir=box=./box:rw",
                "--", "/usr/bin/g++", "-O2", "-std=c++17", "wander.c",
                "-o", "wander")
        print(f"  g++ wander.c  exit={r.returncode}"
              + (f"  {r.stderr.strip().splitlines()[0]}" if r.stderr.strip()
                 and r.returncode else ""))

        r = iso("--cg", "--run", "--dir=box=./box:rw", "--", "/bin/mkdir", "sneaky")
        print(f"  mkdir sneaky/ exit={r.returncode}")
        print(f"  box now holds: {sorted(os.listdir(box))}")

        print()
        print("=" * 74)
        print("PHASE 2 -- RUN: box read-only (the default), tight limits")
        print("=" * 74)
        r = iso("--cg", "--run", "--cg-mem=524288", "--processes=1", "--time=10",
                "--", "./wander")
        for line in r.stdout.strip().splitlines():
            print(f"  {line}")
        if r.returncode != 0:
            print(f"  exit={r.returncode} "
                  f"{r.stderr.strip().splitlines()[:1]}")

        print()
        print("=" * 74)
        print("PHASE 3 -- the real program, same box, same read-only default")
        print("=" * 74)
        r = iso("--cg", "--run", "--cg-mem=524288", "--processes=1", "--time=10",
                "--", "./prog")
        print(f"  {r.stdout.strip()}")
        print(f"  exit={r.returncode}")

        print()
        print("=" * 74)
        print("SUMMARY")
        print("=" * 74)
        print("""
  The two phases differ only in:
      --dir=box=.:rw       (compile)   vs the read-only default (run)
      --cg-mem=4096        (compile)   vs --cg-mem=512          (run)
      --processes=64       (compile)   vs --processes=1          (run)

  One box, created by --init, removed by --cleanup. No watching, no second
  sandbox, no chmod. The read-only side is a mount flag, so it holds even
  inside `sneaky/`, which the player created while the box was writable.
""")
        return 0
    finally:
        iso("--cleanup")


if __name__ == "__main__":
    sys.exit(main())