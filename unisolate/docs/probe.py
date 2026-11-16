#!/usr/bin/env python3
"""unisolate probe — verifies the isolation primitives on this machine.

Run as root inside WSL:
    python3 probe.py

Every check prints [ok] / [FAIL] with the observed value.
Nothing here is unisolate itself; this is the measurement that unisolate
will be built on.
"""

import ctypes
import os
import subprocess
import sys
import time

RUNNER_UID = 999
RUNNER_NAME = "heurena-runner"
CGROUP = "/sys/fs/cgroup/unisolate_probe"

CLONE_NEWNET = 0x40000000
CLONE_NEWNS = 0x00020000
MS_REC = 16384
MS_PRIVATE = 1 << 18

libc = ctypes.CDLL("libc.so.6", use_errno=True)


def chk(name, ok, detail=""):
    mark = "[ok]  " if ok else "[FAIL]"
    print(f"{mark} {name}" + (f"  ->  {detail}" if detail else ""), flush=True)
    return ok


def write_cg(name, value):
    with open(os.path.join(CGROUP, name), "w") as f:
        f.write(value)


def read_cg(name):
    with open(os.path.join(CGROUP, name)) as f:
        return f.read().strip()


def cleanup_cgroup():
    procs = os.path.join(CGROUP, "cgroup.procs")
    if not os.path.exists(procs):
        return
    for pid in read_cg("cgroup.procs").split():
        try:
            os.kill(int(pid), 9)
        except OSError:
            pass
    try:
        os.rmdir(CGROUP)
    except OSError:
        pass


def main():
    if os.geteuid() != 0:
        print("must run as root")
        return 1

    print("=" * 66)
    print("0. environment")
    print("=" * 66)
    print("  kernel   :", os.uname().release)
    print("  distro   :", end=" ")
    for line in open("/etc/os-release"):
        if line.startswith("PRETTY_NAME="):
            print(line.split("=", 1)[1].strip().strip('"'))
    print("  cpus     :", os.cpu_count())
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("MemTotal"):
                print("  memtotal :", line.split()[1], "kB")
                break
    sys.stdout.flush()

    # ---------------------------------------------------------------- user
    print()
    print("=" * 66)
    print("1. shared unprivileged user")
    print("=" * 66)
    try:
        import pwd

        pw = pwd.getpwnam(RUNNER_NAME)
        chk(f"user {RUNNER_NAME} exists", True, f"uid={pw.pw_uid}")
    except KeyError:
        chk(f"user {RUNNER_NAME} exists", False, "run: useradd --system --no-create-home " + RUNNER_NAME)

    # ------------------------------------------------------------- cgroup
    print()
    print("=" * 66)
    print("2. cgroup v2 limits")
    print("=" * 66)
    cleanup_cgroup()
    os.makedirs(CGROUP, exist_ok=True)

    controllers = open("/sys/fs/cgroup/cgroup.controllers").read().split()
    chk("memory controller", "memory" in controllers, " ".join(controllers))
    chk("pids controller", "pids" in controllers)
    chk("cpu controller", "cpu" in controllers)

    # memory
    write_cg("memory.max", "128M")
    write_cg("memory.swap.max", "0")
    t0 = time.time()
    r = subprocess.run(
        ["/usr/bin/python3", "-c", """
import os
open('/sys/fs/cgroup/unisolate_probe/cgroup.procs','w').write(str(os.getpid()))
a = bytearray(400*1024*1024)
for i in range(0, len(a), 4096):
    a[i] = 1
print("ALLOCATED")
"""],
        capture_output=True, text=True, timeout=60,
    )
    killed = r.returncode != 0
    events = read_cg("memory.events")
    oom = "oom_kill 1" in events
    chk("memory.max=128M kills 400MB alloc", killed and oom,
        f"exit={r.returncode} in {time.time()-t0:.2f}s")

    # pids
    write_cg("pids.max", "20")
    r = subprocess.run(
        ["/usr/bin/python3", "-c", """
import os, subprocess, sys
open('/sys/fs/cgroup/unisolate_probe/cgroup.procs','w').write(str(os.getpid()))
made = 0
for _ in range(100):
    try:
        subprocess.Popen([sys.executable, "-c", "import time;time.sleep(2)"])
        made += 1
    except OSError:
        break
print(made)
"""],
        capture_output=True, text=True, timeout=60,
    )
    made = int(r.stdout.strip() or 0)
    chk("pids.max=20 blocks further spawns", 15 <= made <= 25, f"spawned {made} then blocked")
    subprocess.run(["pkill", "-f", "time.sleep(2)"], capture_output=True)

    # cpu
    write_cg("cpu.max", "50000 100000")  # 50% of one core
    r = subprocess.run(
        ["/usr/bin/python3", "-c", """
import os, time
open('/sys/fs/cgroup/unisolate_probe/cgroup.procs','w').write(str(os.getpid()))
def stat():
    d = {}
    for line in open('/sys/fs/cgroup/unisolate_probe/cpu.stat'):
        k, v = line.split()
        d[k] = int(v)
    return d
b = stat(); t0 = time.time()
while time.time() - t0 < 2.0:
    pass
a = stat()
print(f"{(a['usage_usec']-b['usage_usec'])/1e6/(time.time()-t0):.2f}")
"""],
        capture_output=True, text=True, timeout=60,
    )
    ratio = float(r.stdout.strip() or 0)
    chk("cpu.max=50% halves throughput", abs(ratio - 0.5) < 0.15, f"cpu/wall = {ratio:.2f}")

    usage = read_cg("cpu.stat")
    has_usage = "usage_usec" in usage
    chk("cpu.stat exposes cumulative CPU time", has_usage,
        [l for l in usage.splitlines() if "usage_usec" in l][0] if has_usage else "")

    # --------------------------------------------------------- namespaces
    print()
    print("=" * 66)
    print("3. namespaces (in a forked child so our own ns is untouched)")
    print("=" * 66)
    pid = os.fork()
    if pid == 0:
        # child
        ok = True
        if libc.unshare(CLONE_NEWNET | CLONE_NEWNS) != 0:
            e = ctypes.get_errno()
            print(f"[FAIL] unshare(net,mnt) -> {os.strerror(e)}", flush=True)
            os._exit(1)
        print("[ok]   unshare(net,mnt)", flush=True)
        if libc.mount(None, b"/", None, MS_REC | MS_PRIVATE, None) != 0:
            print("[FAIL] mount / private", flush=True)
            ok = False
        else:
            print("[ok]   mount / private", flush=True)
        # hide /mnt
        if libc.mount(b"none", b"/mnt", b"tmpfs", 0, None) == 0:
            hidden = not os.path.exists("/mnt/c")
            print(f"{'[ok]  ' if hidden else '[FAIL]'} hide /mnt -> /mnt/c "
                  f"{'hidden' if hidden else 'VISIBLE'}", flush=True)
        else:
            print("[FAIL] hide /mnt (mount failed)", flush=True)
            ok = False
        # network
        import socket
        try:
            socket.create_connection(("1.1.1.1", 443), timeout=2)
            print("[FAIL] network -> REACHABLE", flush=True)
            ok = False
        except Exception as e:
            print(f"[ok]   network -> blocked ({type(e).__name__})", flush=True)
        sys.stdout.flush()
        os._exit(0 if ok else 1)
    _, status = os.waitpid(pid, 0)
    ns_ok = os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    if not ns_ok:
        chk("namespace isolation", False, f"child exited {os.WEXITSTATUS(status) if os.WIFEXITED(status) else 'by signal'}")

    # ------------------------------------------------------------ setuid
    print()
    print("=" * 66)
    print("4. privilege drop")
    print("=" * 66)
    secret = "/root/unisolate_probe_secret"
    with open(secret, "w") as f:
        f.write("TOP-SECRET\n")
    os.chmod(secret, 0o644)

    r = subprocess.run(
        ["/usr/bin/python3", "-c", """
import os
os.setgroups([]); os.setgid(999); os.setuid(999)
print(os.getuid())
try:
    open('/root/unisolate_probe_secret').read()
    print('READABLE')
except Exception as e:
    print('blocked:' + type(e).__name__)
"""],
        capture_output=True, text=True, timeout=30,
    )
    lines = r.stdout.strip().splitlines()
    uid_ok = lines and lines[0] == "999"
    read_blocked = len(lines) > 1 and lines[1].startswith("blocked")
    chk("setuid(999) takes effect", uid_ok, f"uid={lines[0] if lines else '?'}")
    chk("cannot read /root after drop", read_blocked,
        lines[1] if len(lines) > 1 else "")
    os.remove(secret)

    # -------------------------------------------------------------- pipes
    print()
    print("=" * 66)
    print("5. pipes under full isolation")
    print("=" * 66)
    script = r'''
import ctypes, os, subprocess, sys
libc = ctypes.CDLL("libc.so.6", use_errno=True)
libc.unshare(0x40000000 | 0x00020000)
libc.mount(None, b"/", None, 16384 | (1 << 18), None)
libc.mount(b"none", b"/mnt", b"tmpfs", 0, None)
open("/sys/fs/cgroup/unisolate_probe/cgroup.procs", "w").write(str(os.getpid()))

p = subprocess.Popen(
    ["/usr/bin/python3", "-u", "-c", "import sys\nfor line in sys.stdin:\n    print(line.strip()[::-1], flush=True)"],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    text=True, bufsize=1,
    preexec_fn=lambda: (os.setgroups([]), os.setgid(999), os.setuid(999)),
)
out = []
for msg in ("hello", "world"):
    p.stdin.write(msg + "\n"); p.stdin.flush()
    out.append(p.stdout.readline().strip())
p.stdin.close()
p.wait(timeout=10)
print("|".join(out))
'''
    r = subprocess.run(["/usr/bin/python3", "-u", "-c", script],
                       capture_output=True, text=True, timeout=60)
    echo = r.stdout.strip()
    chk("bidirectional pipes work", echo == "olleh|dlrow", f"got {echo!r}")

    cleanup_cgroup()

    print()
    print("=" * 66)
    print("done")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
