"""Does the cage stop a player from seeing or signalling other processes?

MSG_NOEXEC stops one thing: running a file you wrote. It does not decide
whether the player can see the rest of the machine. Those are separate
namespaces, and `shim.py:_six_steps` calls `unshare` for only three:

    CLONE_NEWNS   mounts
    CLONE_NEWNET  network
    CLONE_NEWIPC  sysv ipc / shm

No CLONE_NEWPID and no CLONE_NEWUSER. This measures what that leaves open.

Run as root in WSL; it inspects the same things a player process could.
"""

from __future__ import annotations

import os
import subprocess
import sys

PLAYER_UID = 65534
PLAYER_GID = 65534


def demote():
    os.setgid(PLAYER_GID)
    os.setuid(PLAYER_UID)


def run(label: str, argv: list[str]) -> tuple[int, str]:
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                          preexec_fn=demote)
    out = (proc.stdout + proc.stderr).strip()
    print(f"  {label}")
    for line in out.splitlines()[:6]:
        print(f"      {line}")
    return proc.returncode, out


def main() -> int:
    print("=" * 76)
    print("WHAT AN UNPRIVILEGED UID CAN SEE WITHOUT A PID NAMESPACE")
    print("=" * 76)
    print(f"  running as uid {PLAYER_UID}, no CLONE_NEWPID")
    print()

    # 1. Can it list every process on the host?
    rc, out = run("ls /proc | head of numeric entries",
                  ["bash", "-c", "ls /proc | grep -c '^[0-9]*$'"])
    print()

    # 2. Can it read another process's command line?
    rc, out = run("read its OWN shell's cmdline via /proc",
                  ["bash", "-c", "tr '\\0' ' ' < /proc/self/cmdline"])
    print()

    rc, out = run("read PID 1's cmdline (another process entirely)",
                  ["bash", "-c", "tr '\\0' ' ' < /proc/1/cmdline 2>&1"])
    print()

    # 3. Can it read other users' process info?
    rc, out = run("list processes owned by root",
                  ["bash", "-c",
                   "ps -eo uid=,pid=,comm= 2>/dev/null | awk '$1==0' | head -5"])
    print()

    # 4. Can it send a signal to another process?
    rc, out = run("kill -0 PID 1 (permission probe, sends nothing)",
                  ["bash", "-c", "kill -0 1 2>&1; echo exit=$?"])
    print()

    # 5. Does it see the host's network interfaces?
    rc, out = run("ip link (network namespace would hide host ifaces)",
                  ["bash", "-c", "ip -o link show 2>/dev/null | head -4"])
    print()

    print("=" * 76)
    print("READING THE RESULTS")
    print("=" * 76)
    print("""
  `/proc` is the host's, because there is no PID namespace. A player can see
  the pid, uid and command line of every process on the box -- other
  players' judges, the sandbox itself, whatever else runs there.

  Reading is limited by ordinary unix permissions (uid 65534 cannot read
  root's memory), but the *existence and identity* of processes is visible.

  That is a different question from MSG_NOEXEC, and noexec does nothing
  about it.
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())