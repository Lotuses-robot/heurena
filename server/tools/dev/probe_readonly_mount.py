"""Read-only by mount, not by mode bits.

Other competitive-programming sandboxes (IOI `isolate` is the reference
implementation, and Judge0 wraps it) do not watch anything. They run the
compile and the program as **two separate invocations** that share a
persistent box directory, and they enforce the difference with mount
options, not with a polling loop:

    isolate --init --box-id=N          # create the box
    isolate --run  --box-id=N -- ./cc  # compile, box is writable
    isolate --run  --box-id=N -- ./prog  # run, box is read-only

The read-only part is a `MS_RDONLY` bind mount, which the kernel enforces
regardless of file modes -- so a player cannot undo it by chmod, and cannot
pre-create a writable subdirectory to sneak past it.

This measures whether that holds: mount a dir read-only, then try to write
from an unprivileged uid, including inside a subdirectory that uid created
while the mount was still writable.

Run as root in WSL.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import tempfile

PLAYER_UID = 65534
PLAYER_GID = 65534

MS_BIND = 1 << 12
MS_REMOUNT = 1 << 5
MS_RDONLY = 1
MS_REC = 1 << 14
MS_PRIVATE = 1 << 18

libc = ctypes.CDLL("libc.so.6", use_errno=True)
libc.mount.restype = ctypes.c_int


def mount(source, target, fstype, flags, data=None):
    rc = libc.mount(
        source.encode() if source else None,
        target.encode(),
        fstype.encode() if fstype else None,
        flags,
        data.encode() if data else None,
    )
    if rc != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), target)


def check(label, fn):
    try:
        fn()
        print(f"    {label}: ALLOWED")
        return True
    except Exception as e:
        print(f"    {label}: {type(e).__name__}")
        return False


def main() -> int:
    root = tempfile.mkdtemp()
    box = os.path.join(root, "box")
    os.makedirs(box)
    try:
        # --- the compile phase: writable, player owns what it creates ---
        os.chmod(root, 0o755)
        os.chmod(box, 0o777)

        with open(os.path.join(box, "model.bin"), "wb") as f:
            f.write(b"\x00" * 4096)
        os.chmod(os.path.join(box, "model.bin"), 0o444)

        def as_player():
            os.setgid(PLAYER_GID)
            os.setuid(PLAYER_UID)

        print("=" * 74)
        print("PHASE 1 -- writable box, player compiles and leaves files")
        print("=" * 74)

        phase1 = r'''
import os, sys
here = os.path.dirname(os.path.abspath(__file__)) if "__file__" in dir() else os.getcwd()
open("prog", "w").write("#!/bin/sh\necho ran\n")
os.chmod("prog", 0o755)
os.mkdir("sneaky")                       # a subdirectory the player owns
open("sneaky/scratch", "w").write("x")
print("compile ok")
'''
        proc = subprocess.run(["python3", "-E", "-s", "-c", phase1], cwd=box,
                              capture_output=True, text=True, timeout=60,
                              preexec_fn=as_player)
        print(f"    {proc.stdout.strip()}")
        print(f"    created: {sorted(os.listdir(box))}")
        print(f"    sneaky/ is writable again later? it exists: "
              f"{os.path.isdir(os.path.join(box, 'sneaky'))}")
        print()

        # --- the run phase: same box, mounted read-only ---
        os.chmod(box, 0o755)
        try:
            mount(box, box, None, MS_BIND, None)
            mount(box, box, None,
                  MS_BIND | MS_REMOUNT | MS_RDONLY, None)
            mounted = True
        except OSError as e:
            print(f"    (could not remount read-only: {e})")
            mounted = False

        print("=" * 74)
        print("PHASE 2 -- same box, read-only mount")
        print("=" * 74)

        phase2 = r'''
import os
def check(label, fn):
    try:
        fn(); print(f"{label}: ALLOWED")
    except Exception as e:
        print(f"{label}: {type(e).__name__}")
check("read model.bin",   lambda: open("model.bin", "rb").read())
check("execute compiled", lambda: os.system("./prog > /dev/null"))
check("write in box",     lambda: open("scratch", "w").write("x"))
check("write in sneaky/", lambda: open("sneaky/scratch2", "w").write("x"))
check("chmod the box",    lambda: os.chmod(".", 0o777))
'''
        proc = subprocess.run(["python3", "-E", "-s", "-c", phase2], cwd=box,
                              capture_output=True, text=True, timeout=60,
                              preexec_fn=as_player)
        for line in proc.stdout.strip().splitlines():
            print(f"    {line}")
        if proc.stderr.strip():
            for line in proc.stderr.strip().splitlines()[:4]:
                print(f"      {line}")

        print()
        print("=" * 74)
        print("WHAT THIS SHOWS")
        print("=" * 74)
        print(f"""
  read-only mount applied: {mounted}

  If `write in sneaky/` is denied, the mount beat the pre-created writable
  subdirectory -- which is the attack that mode bits alone would allow.

  That is the whole trick, and it needs no watching: the compile spawn and
  the run spawn are separate, the box persists between them, and the only
  difference is the mount flag.
""")
        return 0
    finally:
        try:
            mount(box, box, None, MS_REMOUNT, None)
        except OSError:
            pass
        os.chmod(box, 0o755)
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())