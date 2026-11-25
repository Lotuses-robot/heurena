"""Can we allow fork/exec during compile, and forbid it during play?

The natural boundary is `runner.py`: it compiles, then `execv`s into the
program. After that exec, nothing the player does needs to spawn anything --
the protocol is stdin/stdout.

seccomp filters survive `execve`, so a filter installed *before* the final
exec still applies to the program. The catch: execve is itself a syscall, so
a filter that blocks execve also blocks the exec that installs it.

The workable shape is a constructor compiled into the program: the kernel
runs it before `main`, it installs the filter, and `main` runs under it.

This measures whether that actually blocks fork/exec while a normal
stdin/stdout program still works.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

#: Installs a seccomp filter at load time. Everything a player legitimately
#: does (read stdin, write stdout, compute, allocate) stays available.
GUARD_C = r"""
#define _GNU_SOURCE
#include <errno.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <stddef.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <unistd.h>

static int install_guard(void) {
    struct sock_filter filter[] = {
        /* load the syscall number */
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS,
                 offsetof(struct seccomp_data, nr)),
        /* the four ways to start another program */
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_fork,      0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_vfork,     0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_clone,     0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_clone3,    0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_execve,    0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_execveat,  0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
    };
    struct sock_fprog prog = {
        .len = (unsigned short)(sizeof(filter) / sizeof(filter[0])),
        .filter = filter,
    };
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)) return -1;
    if (prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &prog)) return -1;
    return 0;
}

__attribute__((constructor)) static void guard(void) { install_guard(); }
"""

PLAYER_C = r"""
#define _GNU_SOURCE
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <unistd.h>

int main(void) {
    char line[256];

    /* 1. the protocol still works: read a line, answer one */
    if (fgets(line, sizeof line, stdin)) {
        printf("move 7 7\n");
        fflush(stdout);
    }

    /* 2. try to start another program -- this must fail */
    int rc = system("echo SHOULD_NOT_RUN");
    fprintf(stderr, "system() -> %d\n", rc);

    /* 3. try a bare fork */
    pid_t pid = fork();
    fprintf(stderr, "fork() -> %d (errno %d)\n", (int)pid, errno);

    /* 4. try to exec something */
    execl("/bin/echo", "echo", "SHOULD_NOT_RUN", (char *)NULL);
    fprintf(stderr, "execl() returned, errno %d\n", errno);

    printf("done\n");
    return 0;
}
"""


def main() -> int:
    d = tempfile.mkdtemp()
    try:
        guard = os.path.join(d, "guard.c")
        player = os.path.join(d, "main.c")
        with open(guard, "w") as f:
            f.write(GUARD_C)
        with open(player, "w") as f:
            f.write(PLAYER_C)
        out = os.path.join(d, "prog")

        build = subprocess.run(
            ["gcc", "-O2", "-std=c17", "-w", "-o", out, player, guard,
             "-Wl,--undefined=guard"],
            capture_output=True, text=True)
        if build.returncode != 0:
            print("build failed:\n" + build.stderr[:2000])
            return 1

        print("=" * 72)
        print("PROGRAM WITH A SECCOMP GUARD LINKED IN")
        print("=" * 72)
        print()
        proc = subprocess.run([out], input="start black 1\n",
                              capture_output=True, text=True, timeout=30)
        print(f"  exit={proc.returncode}")
        print(f"  stdout: {proc.stdout.strip()!r}")
        print(f"  stderr:")
        for line in proc.stderr.strip().splitlines():
            print(f"      {line}")
        print()

        blocked = ("SHOULD_NOT_RUN" not in proc.stdout
                   and "fork() -> -1" in proc.stderr)
        print("=" * 72)
        print(f"RESULT: fork/exec {'BLOCKED' if blocked else 'NOT blocked'}; "
              f"stdio protocol {'still works' if 'move 7 7' in proc.stdout else 'BROKEN'}")
        print("=" * 72)
        print("""
  If this works, the split is real: `g++` forks and execs freely during the
  compile, and the compiled program is born unable to do either.

  The cost is that every compiled player is linked against a guard object.
  That is a change to `runner.py`'s gcc invocation, not to the cage.
""")
        return 0
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())