"""Can a player compile if its working directory is read-only? (as non-root)

The first version of this probe ran as root, where permission bits do not
apply -- every case "passed" for the wrong reason. The sandbox runs players
as an unprivileged uid from `unisolate`'s pool, so the test has to as well.

This drops to `nobody` for each case.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile

CPP = '#include <cstdio>\nint main(){printf("ok\\n");}\n'
PY = 'print("ok")\n'

#: The uid/gid the sandbox actually uses. `unisolate` hands out a pool of
#: dedicated uids; `nobody` is the closest always-present stand-in.
PLAYER_UID = 65534
PLAYER_GID = 65534


def run_case(label: str, argv: list[str], filename: str, content: str,
             *, work_mode: int, file_mode: int) -> None:
    root = tempfile.mkdtemp()
    work = os.path.join(root, "work")
    os.makedirs(work)
    path = os.path.join(work, filename)
    with open(path, "w") as f:
        f.write(content)
    os.chmod(path, file_mode)
    os.chmod(work, work_mode)
    # Every ancestor must be traversable by the player, and the file must be
    # owned by it -- a 0444 file owned by root is not readable by nobody.
    os.chmod(root, 0o755)
    for target in (root, work, path):
        os.chown(target, PLAYER_UID, PLAYER_GID)

    print(f"=== {label} ===")
    print(f"    cwd {oct(work_mode)}, file {oct(file_mode)}, as uid {PLAYER_UID}")

    def demote():
        os.setgid(PLAYER_GID)
        os.setuid(PLAYER_UID)

    try:
        proc = subprocess.run(argv, cwd=work, capture_output=True, text=True,
                              timeout=120, preexec_fn=demote)
        out = (proc.stdout + proc.stderr).strip().splitlines()
        for line in out[:5]:
            print(f"    {line}")
        print(f"    exit={proc.returncode}")
        left = sorted(os.listdir(work))
        print(f"    files after: {left}")
    except Exception as exc:                          # noqa: BLE001
        print(f"    raised {type(exc).__name__}: {exc}")
    finally:
        os.chmod(work, 0o755)
        shutil.rmtree(root, ignore_errors=True)
    print()


def main() -> int:
    print("=" * 74)
    print("READ-ONLY WORK DIR, RUNNING AS AN UNPRIVILEGED UID")
    print("=" * 74)
    print()

    run_case("python3 main.py, cwd 0500",
             ["python3", "-E", "-s", "main.py"], "main.py", PY,
             work_mode=0o500, file_mode=0o444)

    run_case("g++ -o prog, cwd 0500 (the runner's shape)",
             ["g++", "-O2", "-std=c++17", "-o", "prog", "main.cpp"],
             "main.cpp", CPP,
             work_mode=0o500, file_mode=0o444)

    run_case("g++ -o prog, cwd 0700 (today: writable)",
             ["g++", "-O2", "-std=c++17", "-o", "prog", "main.cpp"],
             "main.cpp", CPP,
             work_mode=0o700, file_mode=0o444)

    run_case("g++ -o /tmp/prog, cwd 0500 (output redirected away)",
             ["g++", "-O2", "-std=c++17", "-o", "/tmp/probe_prog", "main.cpp"],
             "main.cpp", CPP,
             work_mode=0o500, file_mode=0o444)

    print("=" * 74)
    print("HOW TO READ IT")
    print("=" * 74)
    print("""
  exit=0 means the command really ran; permission denied shows as
  "Permission denied" on stderr and a non-zero exit.

  A read-only cwd (0500) allows reading and entering the directory but not
  creating files in it. So an interpreter works and a compiler does not --
  unless the compiler's output is redirected somewhere else that is writable.
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())