"""Can a player write a program to /tmp and run it?

This is what "不给写只给读" would block, and what MSG_NOEXEC would block
instead. Today /tmp inside the cage is a writable tmpfs with exec allowed,
so the question is whether a player can stage a binary there.

Why it matters: a submission is source the platform can inspect. A binary
staged at runtime is not -- so if the cage lets a compiled language write and
execute an arbitrary file, the "you submitted source" property is gone.

Measured as an unprivileged uid, in a directory with the same permissions the
shim gives /tmp (1777).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile

PLAYER_UID = 65534
PLAYER_GID = 65534

#: What the shim mounts /tmp as: MSG_NOSUID | MSG_NODEV, no MSG_NOEXEC.
TMP_LIKE = 0o1777


def demote():
    os.setgid(PLAYER_GID)
    os.setuid(PLAYER_UID)


def main() -> int:
    root = tempfile.mkdtemp()
    staged = os.path.join(root, "tmp")
    os.makedirs(staged)
    os.chmod(root, 0o755)
    os.chmod(staged, TMP_LIKE)
    os.chown(staged, PLAYER_UID, PLAYER_GID)

    print("=" * 72)
    print("CAN A PLAYER STAGE AND RUN A BINARY IN A /tmp-LIKE DIRECTORY?")
    print("=" * 72)
    print(f"  directory mode {oct(TMP_LIKE)} (what the shim gives /tmp)")
    print(f"  running as uid {PLAYER_UID}")
    print()

    # Step 1: write a shell script the way a C++ player's compile step would.
    script = os.path.join(staged, "staged.sh")
    try:
        with open(script, "w") as f:
            f.write('#!/bin/sh\necho STAGED_BINARY_RAN\n')
        os.chmod(script, 0o755)
        print(f"  wrote {script}: OK")
    except OSError as e:
        print(f"  wrote {script}: FAILED ({e})")
        shutil.rmtree(root, ignore_errors=True)
        return 0

    # Step 2: execute it, as the player.
    try:
        proc = subprocess.run([script], capture_output=True, text=True,
                              timeout=30, preexec_fn=demote)
        out = (proc.stdout + proc.stderr).strip()
        print(f"  executed it as uid {PLAYER_UID}: exit={proc.returncode}")
        if out:
            print(f"    output: {out.splitlines()[0]}")
        ran = proc.returncode == 0 and "STAGED_BINARY_RAN" in out
    except Exception as exc:                          # noqa: BLE001
        print(f"  executing raised {type(exc).__name__}: {exc}")
        ran = False

    print()
    print("=" * 72)
    print(f"RESULT: staged binary {'RUNS' if ran else 'does not run'}")
    print("=" * 72)
    print("""
  If it runs, the cage cannot tell "source the platform stored" apart from
  "a file the player wrote at run time". A compiled-language submission
  could ship a small loader and fetch its real payload from model.bin.

  Mounting those directories MSG_NOEXEC stops that, and costs nothing:
  /tmp is where a compiler puts temporary objects that are never executed,
  and /work (where the player's own program lives) keeps exec.
""")

    shutil.rmtree(root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())