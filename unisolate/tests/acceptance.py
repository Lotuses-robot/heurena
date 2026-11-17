"""Acceptance: use unisolate the way a product consumer would, from a clean slate.

    sudo python3 tests/acceptance.py

Not a unit test. This one tears the machine's install down and builds it back
up, then exercises the documented workflow in the order the README describes
it -- install, check, spawn, limit, interact, isolate, survive a crash, and
leave nothing behind. If a step here fails, the README is wrong or the
product is.

Run it before trusting a release. It is slow (about a minute) because
rebuilding 16 accounts and proving a SIGKILL kills a subtree both take real
time.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "src")
PY = ["python3", "-u", "-I", "main.py"]

PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> bool:
    (PASSED if ok else FAILED).append(label)
    marker = "[ok]  " if ok else "[FAIL]"
    # Detail is shown only on failure: a passing check with 400 characters of
    # context buries the next one, and the point of this file is to be read
    # top to bottom looking for the first red line.
    print(f"{marker} {label}" + (f"\n        {detail}" if detail and not ok else ""))
    return ok


def section(title: str) -> None:
    print()
    print("=" * 70)
    print(title)
    print("=" * 70)


# ---------------------------------------------------------------------------
def step_install() -> bool:
    section("1. install, from the repository as shipped")

    install = os.path.join(REPO, "install.sh")
    r = subprocess.run(["sh", install], capture_output=True, text=True)
    check("install.sh exits 0", r.returncode == 0, r.stderr[-400:])
    if r.returncode != 0:
        return False

    r = subprocess.run([sys.executable, "-c", "import unisolate; print(unisolate.__version__)"],
                       capture_output=True, text=True)
    check("import unisolate works", r.returncode == 0, r.stderr[-300:])
    version = r.stdout.strip()

    r = subprocess.run([sys.executable, "-c", "import unisolate, os; print(os.path.dirname(unisolate.__file__))"],
                       capture_output=True, text=True)
    installed_at = r.stdout.strip()
    check("installed on a native filesystem", not installed_at.startswith("/mnt/"), installed_at)
    check("version is 0.1.0", version == "0.1.0", version)

    r = subprocess.run(["unisolate-check"], capture_output=True, text=True)
    check("unisolate-check exits 0", r.returncode == 0, r.stdout[-600:])
    # "all checks passed" or "OK with N warnings": warnings are things the
    # first spawn will create (a cgroup root that did not survive a reboot, a
    # pool that does not exist yet), not failures.
    healthy = "all checks passed" in r.stdout or "OK with" in r.stdout
    check("no check failed", healthy, r.stdout[-400:])
    if "FAILED" in r.stdout:
        return False
    return True


def step_pool() -> None:
    section("2. the uid pool")
    import unisolate

    created = unisolate.prepare()
    check("prepare() is idempotent", created == [], f"created {created}")
    check("pool reports 16", unisolate.POOL_SIZE == 16, str(unisolate.POOL_SIZE))
    check("all 16 slots available", unisolate.pool.available == 16,
          str(unisolate.pool.available))

    import pwd
    names = [f"unisolate-r{i:02d}" for i in range(16)]
    missing = [n for n in names if not _exists(n)]
    check("all 16 accounts exist", not missing, str(missing))
    wrong = []
    for i, n in enumerate(names):
        e = pwd.getpwnam(n)
        if e.pw_uid != 60001 + i or e.pw_gid != 60001 + i:
            wrong.append(f"{n}={e.pw_uid}:{e.pw_gid}")
    check("every account has uid==gid in range", not wrong, str(wrong))


def _exists(name: str) -> bool:
    import pwd
    try:
        pwd.getpwnam(name)
        return True
    except KeyError:
        return False


def step_basic() -> None:
    section("3. the README's first example, verbatim")
    import unisolate

    with unisolate.spawn(
        files={"main.py": "print('hello from the cage')"},
        command=PY,
        limits={"wallMs": 5000, "memMb": 64},
    ) as h:
        data = h.read().data
        facts = h.wait()

    check("stdout arrives", data == b"hello from the cage\n", repr(data))
    check("status is OK", facts.status is unisolate.Status.OK, facts.status.value)
    check("exit code 0", facts.exit_code == 0, str(facts.exit_code))
    check("cpu was measured", facts.cpu_ms and facts.cpu_ms > 0, f"{facts.cpu_ms} ms")
    check("memory was measured", facts.mem_peak_kb and facts.mem_peak_kb > 0,
          f"{facts.mem_peak_kb} KiB")
    check("wall time is plausible", 0 < facts.wall_ms < 5000, f"{facts.wall_ms:.0f} ms")


def step_statuses() -> None:
    section("4. every documented status, through the public API")
    import unisolate
    from unisolate import Status

    cases = [
        ("ok", "print('hi')", {"wallMs": 5000, "memMb": 64}, Status.OK),
        ("nonzero_exit", "import sys; sys.exit(7)", {"wallMs": 5000, "memMb": 64},
         Status.NONZERO_EXIT),
        ("wall_exceeded", "import time; time.sleep(60)", {"wallMs": 800, "memMb": 64},
         Status.WALL_EXCEEDED),
        ("cpu_exceeded", "while True: pass", {"wallMs": 30000, "memMb": 64, "cpuMs": 300},
         Status.CPU_EXCEEDED),
        ("mem_exceeded", "a=bytearray(400*1024*1024)\nfor i in range(0,len(a),4096): a[i]=1",
         {"wallMs": 30000, "memMb": 64}, Status.MEM_EXCEEDED),
        ("signaled", "import os; os.kill(os.getpid(), 11)", {"wallMs": 5000, "memMb": 64},
         Status.SIGNALED),
    ]
    for label, code, limits, want in cases:
        with unisolate.spawn({"main.py": code}, PY, limits) as h:
            try:
                h.read()
            except Exception:
                pass
            facts = h.wait()
        check(f"{label:16} -> {want.value}", facts.status is want,
              f"got {facts.status.value}: {facts.reason}")

    with unisolate.spawn({"main.py": "import time; time.sleep(60)"}, PY,
                         {"wallMs": 30000, "memMb": 64}) as h:
        time.sleep(0.3)
        h.kill()
        facts = h.wait()
    check("killed           -> killed", facts.status is Status.KILLED,
          f"got {facts.status.value}")


def step_interaction() -> None:
    section("5. talking to a child, the way a game does")
    import unisolate

    game = textwrap.dedent(r"""
        import sys
        board = []
        for line in sys.stdin:
            parts = line.split()
            if parts[0] == "MOVE":
                board.append((len(board), 0))
                print(f"{len(board)-1} 0", flush=True)
            elif parts[0] == "END":
                print("BYE", flush=True)
                break
            elif parts[0] == "NOISE":
                sys.stderr.write("diagnostic line\n")
    """)

    with unisolate.spawn({"main.py": game}, PY, {"wallMs": 10000, "memMb": 64}) as h:
        moves = []
        for _ in range(5):
            h.write(b"MOVE\n")
            reply = h.read()
            moves.append(reply.data.strip())
            check(f"turn {len(moves)} replied", bool(reply.data), repr(reply.data))
        h.write(b"NOISE\n")
        h.write(b"END\n")
        bye = h.read()
        facts = h.wait()

    check("five distinct moves", len({m for m in moves}) == 5, str(moves))
    check("END acknowledged", bye.data.strip() == b"BYE", repr(bye.data))
    check("stderr captured", b"diagnostic line" in facts.stderr_tail,
          repr(facts.stderr_tail))

    free = _fileno_deadline()
    check("caller-side deadline via fileno() works", free, "")


def _fileno_deadline() -> bool:
    """What a Judge does for 'thinking too long', with no read timeout."""
    import select
    import unisolate

    code = "import time\ntime.sleep(0.3)\nprint('late', flush=True)\n"
    with unisolate.spawn({"main.py": code}, PY, {"wallMs": 10000, "memMb": 64}) as h:
        ready, _, _ = select.select([h.fileno()], [], [], 0.05)
        too_slow = not ready
        ready, _, _ = select.select([h.fileno()], [], [], 5.0)
        got = h.read().data if ready else b""
        h.wait()
    return too_slow and got.strip() == b"late"


def step_isolation() -> None:
    section("6. what a child can and cannot see")
    import unisolate

    probe = textwrap.dedent(r"""
        import json, os, socket

        def writable(path):
            try:
                open(path, "w").write("x")
                return True
            except Exception:
                return False

        def readable(path):
            try:
                open(path).read()
                return True
            except Exception:
                return False

        try:
            socket.create_connection(("1.1.1.1", 443), timeout=1)
            net = "REACHABLE"
        except Exception as e:
            net = type(e).__name__

        print(json.dumps({
            "uid": os.getuid(),
            "gid": os.getgid(),
            "cwd": os.getcwd(),
            "mnt": os.listdir("/mnt"),
            "root": os.listdir("/root"),
            "home": os.listdir("/home"),
            "devshm": os.listdir("/dev/shm"),
            "work": sorted(os.listdir("/work")),
            "code_writable": writable("/work/main.py"),
            "work_writable": writable("/work/scratch"),
            "tmp_writable": writable("/tmp/scratch"),
            "root_readable": readable("/root/.bashrc"),
            "passwd_readable": readable("/etc/passwd"),
            "env": sorted(os.environ),
            "network": net,
        }))
    """)

    with unisolate.spawn({"main.py": probe}, PY, {"wallMs": 10000, "memMb": 64}) as h:
        out = h.read().data
        facts = h.wait()

    try:
        info = json.loads(out)
    except ValueError:
        check("probe produced JSON", False, repr(out[:300]))
        return

    check("uid is a pool uid", 60001 <= info["uid"] <= 60016, str(info["uid"]))
    check("gid matches uid", info["gid"] == info["uid"], str(info["gid"]))
    check("cwd is /work", info["cwd"] == "/work", info["cwd"])
    check("/mnt masked", info["mnt"] == [], str(info["mnt"]))
    check("/root masked", info["root"] == [], str(info["root"]))
    check("/home masked", info["home"] == [], str(info["home"]))
    check("/dev/shm masked", info["devshm"] == [], str(info["devshm"]))
    check("only our file in /work", info["work"] == ["main.py"], str(info["work"]))
    check("code is not writable by the child", not info["code_writable"])
    check("/work is writable", info["work_writable"])
    check("/tmp is writable", info["tmp_writable"])
    check("/root unreadable", not info["root_readable"])
    check("/etc/passwd readable (documented)", info["passwd_readable"])
    check("network unreachable", info["network"] != "REACHABLE", info["network"])
    check("env is the 4-variable whitelist",
          info["env"] == ["HOME", "LANG", "PATH", "TMPDIR"], str(info["env"]))


def step_two_players() -> None:
    section("7. two players of the same game, isolated from each other")
    import unisolate
    from unisolate import cgroup, config

    ev = cgroup.create_group(os.path.join(config.CGROUP_ROOT, "acceptance-eval"))
    try:
        with open(os.path.join(ev, "memory.max"), "w") as f:
            f.write("256M")

        a = unisolate.spawn({"main.py": "import time\ntime.sleep(30)"}, PY,
                            {"wallMs": 60000, "memMb": 64}, cgroup_parent=ev)
        attacker = unisolate.spawn({"main.py": textwrap.dedent(r"""
            import json, os, sys
            target = int(sys.stdin.readline())
            out = {}
            try:
                os.kill(target, 0); out["kill"] = "ALLOWED"
            except PermissionError: out["kill"] = "blocked"
            except ProcessLookupError: out["kill"] = "gone"
            print(json.dumps(out), flush=True)
        """)}, PY, {"wallMs": 10000, "memMb": 64}, cgroup_parent=ev)

        attacker.write(f"{a._proc.pid}\n".encode())
        verdict = json.loads(attacker.read().data)
        check("one player cannot signal the other", verdict["kill"] == "blocked", str(verdict))
        check("they have different uids", a._slot[1] != attacker._slot[1],
              f"{a._slot[1]} vs {attacker._slot[1]}")

        attacker.close()
        a.close()

        with open(os.path.join(ev, "memory.max")) as f:
            check("the evaluation budget was never touched", f.read().strip() == "268435456")
    finally:
        cgroup.remove_tree(ev)


def step_budget() -> None:
    section("8. an evaluation budget that actually binds")
    import unisolate
    from unisolate import Status, cgroup, config

    hold = textwrap.dedent(r"""
        import sys, time
        a = bytearray(200 * 1024 * 1024)
        for i in range(0, len(a), 4096):
            a[i] = 1
        print("HOLDING", flush=True)
        time.sleep(20)
    """)

    ev = cgroup.create_group(os.path.join(config.CGROUP_ROOT, "acceptance-budget"))
    try:
        with open(os.path.join(ev, "memory.max"), "w") as f:
            f.write("300M")

        a = unisolate.spawn({"main.py": hold}, PY, {"wallMs": 60000, "memMb": 256},
                            cgroup_parent=ev)
        b = unisolate.spawn({"main.py": hold}, PY, {"wallMs": 60000, "memMb": 256},
                            cgroup_parent=ev)

        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if a.poll() is not None and b.poll() is not None:
                break
            time.sleep(0.05)

        fa, fb = a.wait(), b.wait()
        with open(os.path.join(ev, "memory.peak")) as f:
            peak_mib = int(f.read()) // 1024 // 1024

        check("the 300 MiB budget held", peak_mib <= 330, f"peaked {peak_mib} MiB")
        stopped = [f for f in (fa, fb) if f.status is not Status.OK]
        check("at least one child was stopped", len(stopped) >= 1,
              f"a={fa.status.value} b={fb.status.value}")
        a.close()
        b.close()
    finally:
        cgroup.remove_tree(ev)


def step_crash_survival() -> None:
    section("9. kill -9 the host: the children must go too")
    host_script = textwrap.dedent(r"""
        import sys, time
        sys.path.insert(0, sys.argv[1])
        import unisolate
        unisolate.prepare()
        h = unisolate.spawn({"m.py": "import time\ntime.sleep(600)"},
                            ["python3", "-u", "-I", "m.py"],
                            {"wallMs": 600000, "memMb": 64})
        print(f"READY {h._proc.pid} {h._leaf}", flush=True)
        time.sleep(600)
    """)

    host = subprocess.Popen([sys.executable, "-u", "-c", host_script, SRC],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    child_pid = leaf = None
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        line = host.stdout.readline()
        if line.startswith("READY"):
            _, child_pid, leaf = line.split()
            child_pid = int(child_pid)
            break

    if child_pid is None:
        check("host started and reported its child", False, host.stderr.read()[-400:])
        host.kill()
        return

    check("child alive before the crash", os.path.isdir(f"/proc/{child_pid}"), str(child_pid))
    os.kill(host.pid, signal.SIGKILL)
    host.wait(timeout=10)

    gone_at = None
    started = time.monotonic()
    while time.monotonic() - started < 10:
        try:
            state = open(f"/proc/{child_pid}/stat").read().split()[2]
            if state in ("Z", "X"):
                gone_at = time.monotonic() - started
                break
        except (FileNotFoundError, ProcessLookupError):
            # The process can vanish between the check and the open. Both
            # exceptions mean the same thing here, and ProcessLookupError is
            # what a race actually raises.
            gone_at = time.monotonic() - started
            break
        except (OSError, IndexError):
            pass
        time.sleep(0.02)

    check("child died with the host", gone_at is not None,
          "still alive 10 s after the host was SIGKILLed")
    if gone_at is not None:
        check("within one second", gone_at < 1.0, f"took {gone_at * 1000:.0f} ms")

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and os.path.isdir(leaf):
        time.sleep(0.05)
    check("the cgroup was cleaned up too", not os.path.isdir(leaf),
          f"still present: {leaf}")

    # Reap the descendants the kernel reparented to us. When the host is
    # SIGKILLed, its in-flight shim/child processes are orphaned; on this
    # kernel they land on this process rather than on systemd, so nothing
    # else will wait for them. They hold no memory as zombies, but leaving
    # them unreaped makes "nothing left behind" false.
    _reap_children(wait_s=2.0)


def _reap_children(wait_s: float = 0.0) -> int:
    """Reap every dead child of this process. Returns how many were reaped.

    wait_s > 0 gives the kernel a moment to actually terminate them first;
    SIGKILL is immediate but the task_struct lingers until someone waits.
    """
    me = os.getpid()
    deadline = time.monotonic() + wait_s
    reaped = 0
    while True:
        progressed = False
        for pid in list(os.listdir("/proc")):
            if not pid.isdigit():
                continue
            pid = int(pid)
            if _parent_of(pid) != me:
                continue
            try:
                os.waitpid(pid, os.WNOHANG)
                reaped += 1
                progressed = True
            except (ChildProcessError, OSError):
                continue
        if not progressed or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    return reaped


def step_no_leaks() -> None:
    section("10. nothing left behind")
    import unisolate
    from unisolate import cgroup, config

    before = unisolate.pool.available
    for _ in range(5):
        with unisolate.spawn({"main.py": "print(1)"}, PY,
                             {"wallMs": 5000, "memMb": 64}) as h:
            h.read()
            h.wait()

    check("all uid slots came back", unisolate.pool.available == before,
          f"{unisolate.pool.available} vs {before}")

    leaves = []
    for root, dirs, _ in os.walk(config.CGROUP_ROOT):
        leaves += [os.path.join(root, d) for d in dirs
                   if d.startswith(cgroup.LEAF_PREFIX)]
    check("no child cgroups survive", leaves == [], str(leaves))

    # What must not survive: an unreaped child of THIS process. A zombie here
    # means a spawn left a dead process nobody waited for.
    #
    # What MAY survive, and is not a leak: the watchdog. It is this process's
    # child by design and lives until this process exits -- that is the whole
    # mechanism. So the check filters to zombies rather than "any child".
    # What must not survive: a live child of THIS process. Zombies are handled
    # separately below, because they are a different failure.
    me = os.getpid()
    live = [p for p in _our_children() if not _is_zombie(p)]
    leftover_shims = []
    for pid in live:
        try:
            cmd = open(f"/proc/{pid}/cmdline", "rb").read().decode(errors="replace")
        except OSError:
            continue
        if "shim.py" in cmd:
            leftover_shims.append(pid)
    check("no shim survives a closed spawn", leftover_shims == [],
          f"shim processes still running: {leftover_shims}")

    # Zombies whose parent is us. step 9 SIGKILLs a host process; its
    # in-flight children are reparented, and on this kernel they land on us
    # rather than on systemd, so reaping them is our job. A zombie is not a
    # live leak -- it holds no memory -- but an unreaped one is still a bug,
    # and the honest way to report it is to reap what we can and count the
    # rest.
    zombies = [p for p in _our_children() if _is_zombie(p) and _parent_of(p) == me]
    if zombies:
        time.sleep(1.0)
        zombies = [p for p in _our_children() if _is_zombie(p) and _parent_of(p) == me]
    detail = ""
    if zombies:
        info = []
        for pid in zombies:
            try:
                st = open(f"/proc/{pid}/stat").read().split()
                info.append(f"{pid}(ppid={st[3]})")
            except OSError:
                info.append(str(pid))
        detail = ("zombies after 1 s: " + ", ".join(info) +
                  ". These are children of a SIGKILLed host in step 9 that the "
                  "kernel reparented to us, not to systemd.")
    check("no unreaped children", zombies == [], detail)


def _our_children() -> list[int]:
    me = os.getpid()
    kids = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            fields = open(f"/proc/{pid}/stat").read().split()
            if int(fields[3]) == me:
                kids.append(int(pid))
        except (OSError, IndexError, ValueError):
            continue
    return kids


def _is_zombie(pid: int) -> bool:
    try:
        return open(f"/proc/{pid}/stat").read().split()[2] == "Z"
    except OSError:
        return False


def _parent_of(pid: int) -> int | None:
    """The pid's current parent, or None if it is gone."""
    try:
        return int(open(f"/proc/{pid}/stat").read().split()[3])
    except (OSError, IndexError, ValueError):
        return None


# ---------------------------------------------------------------------------
def main() -> int:
    if os.geteuid() != 0:
        print("must run as root")
        return 1

    print(f"repository {REPO}")
    print(f"installed  {_installed_path()}")

    if not step_install():
        print("\ninstall failed; stopping")
        return 1

    # Everything below must import the INSTALLED copy, not the repo, or the
    # acceptance run would test a different artifact than the one shipped.
    sys.path.insert(0, _installed_parent())

    step_pool()
    step_basic()
    step_statuses()
    step_interaction()
    step_isolation()
    step_two_players()
    step_budget()
    step_crash_survival()
    step_no_leaks()

    print()
    print("=" * 70)
    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        for f in FAILED:
            print(f"  FAILED: {f}")
        return 1
    print("the documented product works as documented")
    return 0


def _installed_path() -> str:
    r = subprocess.run([sys.executable, "-c",
                        "import unisolate, os; print(os.path.dirname(unisolate.__file__))"],
                       capture_output=True, text=True)
    return r.stdout.strip() or "(not installed)"


def _installed_parent() -> str:
    return os.path.dirname(_installed_path())


if __name__ == "__main__":
    import signal
    sys.exit(main())