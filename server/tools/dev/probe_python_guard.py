"""Does the same compile/play split exist for Python?

For a compiled language the boundary is `runner.py`: it compiles, then
`execv`s into the program, and the program can carry a seccomp guard that the
kernel installs at load time.

Python has no such moment. `python3 main.py` is the interpreter itself, and
the player's code is data it reads. Nothing can distinguish "importing the
standard library" from "running the player's file" -- and exec/eval/spawn are
all reachable from the language.

This measures what Python can still do if the *cage* blocks fork/exec for it,
and whether that breaks normal play.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

PLAYER = """
import os, subprocess, sys

line = sys.stdin.readline()
if line:
    print("move 7 7", flush=True)

print("spawn ->", end=" ")
try:
    subprocess.run(["/bin/echo", "SHOULD_NOT_RUN"], check=True)
except Exception as e:
    print(type(e).__name__)

print("exec  ->", end=" ")
try:
    exec(compile("print('INDIRECT_CODE')", "<model.bin>", "exec"))
except Exception as e:
    print(type(e).__name__)

print("done")
"""

#: A preload that installs the same seccomp filter into the interpreter at
#: startup. This is the only place Python could be guarded, and it guards
#: the interpreter -- including its own module imports.
GUARD_PY_C = r"""
#define _GNU_SOURCE
#include <errno.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <stddef.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <unistd.h>

__attribute__((constructor)) static void guard(void) {
    struct sock_filter filter[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_fork,    0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_vfork,   0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_execve,  0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };
    struct sock_fprog prog = {
        .len = (unsigned short)(sizeof(filter) / sizeof(filter[0])),
        .filter = filter,
    };
    prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
    prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &prog);
}
"""


def main() -> int:
    d = tempfile.mkdtemp()
    try:
        player = os.path.join(d, "main.py")
        with open(player, "w") as f:
            f.write(PLAYER)
        guard_c = os.path.join(d, "guard.c")
        with open(guard_c, "w") as f:
            f.write(GUARD_PY_C)
        guard_so = os.path.join(d, "guard.so")
        build = subprocess.run(
            ["gcc", "-shared", "-fPIC", "-O2", "-o", guard_so, guard_c],
            capture_output=True, text=True)
        if build.returncode != 0:
            print("guard build failed:\n" + build.stderr[:1000])
            return 1

        print("=" * 74)
        print("PYTHON, UNGUARDED")
        print("=" * 74)
        proc = subprocess.run([sys.executable, "-E", "-s", player],
                              input="start black 1\n", capture_output=True,
                              text=True, timeout=60)
        for line in proc.stdout.strip().splitlines():
            print(f"  {line}")
        print(f"  exit={proc.returncode}")
        print()

        print("=" * 74)
        print("PYTHON WITH fork/exec BLOCKED BY A PRELOADED FILTER")
        print("=" * 74)
        env = {**os.environ, "LD_PRELOAD": guard_so}
        proc = subprocess.run([sys.executable, "-E", "-s", player],
                              input="start black 1\n", capture_output=True,
                              text=True, timeout=60, env=env)
        out = proc.stdout.strip().splitlines()
        for line in out[:8]:
            print(f"  {line}")
        if proc.stderr.strip():
            print("  stderr:")
            for line in proc.stderr.strip().splitlines()[:4]:
                print(f"      {line}")
        print(f"  exit={proc.returncode}")

        print()
        print("=" * 74)
        print("WHAT THIS SHOWS")
        print("=" * 74)
        print("""
  If the interpreter starts at all under the filter, then spawn is blocked.
  But `exec()` / `compile()` still run -- they are language features, not
  processes. So a Python player can still execute arbitrary code from
  model.bin without ever forking.

  That is the asymmetry: the compile/play split works for compiled languages
  because the compiler is a separate process that can be fenced off. Python
  has no compiler, so there is no moment to fence.
""")
        return 0
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())