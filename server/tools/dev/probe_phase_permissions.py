"""A permission split without hand-written BPF.

Hand-assembling seccomp jump offsets produced two wrong filters in a row: one
segfaulted, one denied reads. The offsets are the entire correctness argument
for a filter, and getting them right by hand is a bad use of the mechanism.

There is a simpler boundary that gives the same split:

    compile phase   the work dir is writable      -> the compiler writes ./prog
    play phase      the work dir is read-only     -> nothing to write to

Both phases are the same uid, same namespace, same cgroup. The only thing
that changes is the mode on one directory, and the runner changes it at the
same moment it changes what is running.

This measures whether dropping to read-only at exec time actually stops a
player from writing, while leaving reads and the stdio protocol alone.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

PLAYER_UID = 65534
PLAYER_GID = 65534

RUNNER = r'''
import os, subprocess, sys

source, output, *compiler = sys.argv[1:]
work = os.path.dirname(os.path.abspath(__file__))

# ---- COMPILE PHASE: the directory is writable, so -o lands here ----
build = subprocess.run([*compiler, "-o", output, source],
                       capture_output=True, text=True)
if build.returncode != 0:
    sys.stderr.write(build.stderr[:2000])
    sys.exit(2)

# ---- close the write permission for the rest of the evaluation ----
os.chmod(work, 0o555)          # r-xr-xr-x: readable, enterable, not writable

os.execv("./" + output, ["./" + output])
'''

PLAYER = r'''
import os, sys

line = sys.stdin.readline()
print("move 7 7", flush=True)

here = os.path.dirname(os.path.abspath(__file__))


def report(label, fn):
    try:
        fn()
        print(f"{label}: ALLOWED")
    except Exception as e:
        print(f"{label}: {type(e).__name__}")


report("read model.bin", lambda: open("model.bin", "rb").read())
report("write in work",  lambda: open("scratch", "w").write("x"))
report("mkdir in work",  lambda: os.mkdir(os.path.join(here, "sub")))
report("chmod it back",  lambda: os.chmod(here, 0o755))

print("done", flush=True)
'''


def main() -> int:
    d = tempfile.mkdtemp()
    work = os.path.join(d, "work")
    os.makedirs(work)
    try:
        for name, body in (("runner.py", RUNNER), ("main.py", PLAYER)):
            with open(os.path.join(work, name), "w") as f:
                f.write(body)
        with open(os.path.join(work, "model.bin"), "wb") as f:
            f.write(b"\x00" * 1024)

        os.chmod(os.path.join(work, "runner.py"), 0o555)
        os.chmod(os.path.join(work, "main.py"), 0o555)
        os.chmod(os.path.join(work, "model.bin"), 0o444)
        os.chmod(d, 0o755)
        # The work dir itself stays owned by root, which is what the real
        # shim does: the tmpfs is mounted by root and never chowned. A
        # non-owner cannot chmod a directory back, so the player cannot undo
        # the read-only switch. Only the FILES are owned by the player.
        os.chown(d, PLAYER_UID, PLAYER_GID)
        os.chown(work, 0, 0)
        os.chmod(work, 0o777)
        for name in ("runner.py", "main.py", "model.bin"):
            os.chown(os.path.join(work, name), PLAYER_UID, PLAYER_GID)

        cc = os.path.join(d, "fakecc")
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "fakecc.py")) as f:
            cc_body = f.read()
        with open(cc, "w") as f:
            f.write(cc_body)
        os.chmod(cc, 0o755)
        os.chown(cc, PLAYER_UID, PLAYER_GID)

        def demote():
            os.setgid(PLAYER_GID)
            os.setuid(PLAYER_UID)

        print("=" * 74)
        print("COMPILE WRITABLE -> chmod 0555 -> PLAY READ-ONLY")
        print("=" * 74)
        print(f"  running as uid {PLAYER_UID}")
        print()
        proc = subprocess.run(
            [sys.executable, "-u", "-E", "-s", "runner.py",
             "main.py", "prog", cc],
            input="start black 1" + chr(10), capture_output=True, text=True,
            cwd=work, timeout=120, preexec_fn=demote)
        for line in proc.stdout.strip().splitlines():
            print(f"    {line}")
        if proc.stderr.strip():
            print("    stderr:")
            for line in proc.stderr.strip().splitlines()[:6]:
                print(f"      {line}")
        print(f"    exit={proc.returncode}")
        print()

        out = proc.stdout
        compiled = "move 7 7" in out
        read_ok = "read model.bin: ALLOWED" in out
        write_blocked = "write in work: PermissionError" in out
        chmod_blocked = "chmod it back: PermissionError" in out
        print("=" * 74)
        print(f"  compiles and runs      : {compiled}")
        print(f"  can still read files   : {read_ok}")
        print(f"  cannot write in /work  : {write_blocked}")
        print(f"  cannot undo the chmod  : {chmod_blocked}")
        print("=" * 74)
        return 0
    finally:
        os.chmod(work, 0o755)
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())