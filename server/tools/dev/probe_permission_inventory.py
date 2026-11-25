"""What can a player actually do today? One list, measured.

Before arguing about whether MSG_NOEXEC is "enough", measure what the current
cage allows. Every line here runs as the unprivileged uid the sandbox hands
out, in a directory with the same permissions the shim gives /work and /tmp.

This is not an exploit -- it is an inventory. The question "is X enough?"
cannot be answered without knowing what the rest of the list looks like.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

PLAYER_UID = 65534
PLAYER_GID = 65534

PROBE = r'''
import os, socket, sys

def check(label, fn):
    try:
        r = fn()
        print(f"{label:<38} ALLOWED{r if r else ''}")
    except Exception as e:
        print(f"{label:<38} {type(e).__name__}")

here = os.getcwd()

# --- filesystem ----------------------------------------------------------
check("read a file in the work dir", lambda: len(open("main.py").read()))
check("write a new file in the work dir",
      lambda: open("scratch", "w").write("x"))
check("create a subdirectory",
      lambda: os.mkdir("sub"))
check("chmod a file we own",
      lambda: os.chmod("main.py", 0o777))

# --- what is visible outside the work dir --------------------------------
check("read /etc/passwd", lambda: len(open("/etc/passwd").read()))
check("read /proc/self/environ", lambda: len(open("/proc/self/environ").read()))
check("list /proc (host processes visible)",
      lambda: len([p for p in os.listdir("/proc") if p.isdigit()]))
check("read /proc/1/cmdline",
      lambda: open("/proc/1/cmdline", "rb").read())
check("list the evaluation dir itself",
      lambda: sorted(os.listdir(os.path.dirname(here)))[:3])

# --- processes -----------------------------------------------------------
def _fork():
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    os.waitpid(pid, 0)
check("fork", _fork)
check("run a program via system()",
      lambda: os.system("true") == 0)
def _exec():
    pid = os.fork()
    if pid == 0:
        os.execv("/bin/sh", ["sh", "-c", "exit 0"])
    _, status = os.waitpid(pid, 0)
    if status != 0:
        raise OSError("child failed")
check("exec /bin/sh", _exec)

# --- network -------------------------------------------------------------
def tcp():
    s = socket.socket()
    s.settimeout(2)
    s.connect(("127.0.0.1", 8081))
    return " (connected to 127.0.0.1:8081)"
check("connect to the host loopback", tcp)

check("resolve a DNS name",
      lambda: socket.gethostbyname("example.com"))
'''


def main() -> int:
    d = tempfile.mkdtemp()
    work = os.path.join(d, "work")
    os.makedirs(work)
    try:
        with open(os.path.join(work, "main.py"), "w") as f:
            f.write(PROBE)
        os.chmod(os.path.join(work, "main.py"), 0o444)
        os.chmod(d, 0o755)
        os.chmod(work, 0o777)          # what the shim's tmpfs gives /work
        os.chown(d, PLAYER_UID, PLAYER_GID)
        os.chown(work, PLAYER_UID, PLAYER_GID)

        def demote():
            os.setgid(PLAYER_GID)
            os.setuid(PLAYER_UID)

        print("=" * 78)
        print("WHAT A PLAYER CAN DO, AS THE SANDBOX'S UNPRIVILEGED UID")
        print("=" * 78)
        print(f"  uid {PLAYER_UID}, work dir mode 0777 (tmpfs-like)")
        print()

        proc = subprocess.run(["python3", "-E", "-s", "main.py"],
                              cwd=work, capture_output=True, text=True,
                              timeout=120, preexec_fn=demote)
        for line in proc.stdout.strip().splitlines():
            print(f"  {line}")
        if proc.stderr.strip():
            print("  stderr:")
            for line in proc.stderr.strip().splitlines()[:6]:
                print(f"    {line}")

        print()
        print("=" * 78)
        print("HOW TO READ IT")
        print("=" * 78)
        print("""
  The lines above run OUTSIDE the sandbox's namespaces (this probe is a
  plain process, not a shim child), so /proc and the network are the host's.
  Inside the real cage, NEWNET hides the network, and the masked dirs are
  empty tmpfs.

  What this inventory shows is the shape of the problem: "give the player
  read-only access" is one line item out of a dozen. There are two separate
  questions and MSG_NOEXEC answers neither completely:

    can the player WRITE?     MSG_NOEXEC says nothing about writing.
    can the player EXECUTE?   MSG_NOEXEC stops it in the masked dirs only.
""")
        return 0
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())