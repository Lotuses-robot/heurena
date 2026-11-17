"""Reproduce the two defects reported by the sandbox team.

Kept in the repo so the fixes can be re-verified after any change, and so the
report's claims are checkable rather than remembered.

    sudo python3 tests/regression_reported.py

Defect 1: Handle.wait() raised after 5 s instead of waiting for the child.
Defect 2: the watchdog guarded only the first cgroup_parent, so children
          spawned under other parents survived the host with no limit left
          to enforce them.

Each check prints PASS or FAIL and the measured numbers. The child in defect
2 runs with wallMs=3000 while the host is killed at t=0, so a survivor at
t=20 s proves nothing was enforcing it.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "src")
PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> bool:
    (PASSED if ok else FAILED).append(label)
    print(f"{'[ok]  ' if ok else '[FAIL]'} {label}" + (f"\n        {detail}" if detail else ""))
    return ok


def alive(pid: int) -> bool:
    try:
        return open(f"/proc/{pid}/stat").read().split()[2] not in ("Z", "X")
    except (FileNotFoundError, IndexError):
        return False


def gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.02)
    return False


# --- defect 1 --------------------------------------------------------------
def check_wait_blocks() -> None:
    print("\n" + "=" * 68)
    print("defect 1: wait() must wait for the child, not for a teardown budget")
    print("=" * 68)
    import unisolate

    h = unisolate.spawn(
        files={"m.py": "import time\nprint('up', flush=True)\ntime.sleep(8)\n"},
        command=["python3", "-u", "-I", "m.py"],
        limits={"wallMs": 20_000, "memMb": 64})
    started = time.monotonic()
    try:
        facts = h.wait()
    except RuntimeError as e:
        check("wait() returns instead of raising", False,
              f"RuntimeError after {time.monotonic() - started:.1f}s: {e}")
        try:
            h.kill()
            h.wait()
        except RuntimeError:
            pass
        h.close()
        return
    elapsed = time.monotonic() - started
    h.close()

    check("wait() returns instead of raising", True)
    check("it returned after the child finished, not at 5 s",
          elapsed > 7.0, f"{elapsed:.1f}s")
    check("and the child exited normally",
          facts.status is unisolate.Status.OK, facts.status.value)


# --- defect 2 --------------------------------------------------------------
HOST = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
import unisolate
from unisolate import cgroup, config

unisolate.prepare()
pids, leaves = [], []
for i in range(3):
    ev = cgroup.create_group(f"{config.CGROUP_ROOT}/regress-multi-{i}")
    h = unisolate.spawn(
        files={"m.py": "import time\ntime.sleep(600)\n"},
        command=["python3", "-u", "-I", "m.py"],
        limits={"wallMs": 3000, "memMb": 64},
        cgroup_parent=ev)
    pids.append(h._proc.pid)
    leaves.append(h._leaf)
print("READY", " ".join(str(p) for p in pids), " ".join(leaves), flush=True)
time.sleep(600)
'''


def check_every_parent_guarded() -> None:
    print("\n" + "=" * 68)
    print("defect 2: children under every cgroup_parent must die with the host")
    print("=" * 68)

    from unisolate import cgroup, config

    for i in range(3):
        cgroup.remove_tree(os.path.join(config.CGROUP_ROOT, f"regress-multi-{i}"))

    host = subprocess.Popen([sys.executable, "-u", "-c", HOST, SRC],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    pids, leaves = [], []
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        line = host.stdout.readline()
        if line.startswith("READY"):
            parts = line.split()
            half = (len(parts) - 1) // 2
            pids = [int(p) for p in parts[1:1 + half]]
            leaves = parts[1 + half:]
            break
        if not line and host.poll() is not None:
            break

    if len(pids) != 3:
        check("host started 3 children under 3 parents", False,
              host.stderr.read()[-500:])
        host.kill()
        return
    check("host started 3 children under 3 parents", True,
          f"wallMs=3000 each; survivors at t=20 s mean no limit is enforcing them")

    os.kill(host.pid, signal.SIGKILL)
    host.wait(timeout=10)
    killed_at = time.monotonic()

    time.sleep(20)
    survivors = [p for p in pids if alive(p)]
    check("no child outlives the host", survivors == [],
          f"{len(survivors)} of 3 still alive {time.monotonic() - killed_at:.0f}s "
          f"after SIGKILL: {survivors}")

    lingering = [p for p in leaves if os.path.isdir(p)]
    check("no host subtree is left behind", lingering == [], str(lingering))

    for pid in survivors:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    for i in range(3):
        cgroup.remove_tree(os.path.join(config.CGROUP_ROOT, f"regress-multi-{i}"))


# --- defect 3 (documentation gap) -----------------------------------------
def check_swap_gap() -> None:
    print("\n" + "=" * 68)
    print("documentation gap: a parent budget needs swap.max=0 as well")
    print("=" * 68)
    from unisolate import cgroup, config

    def run_with(swap_disabled: bool) -> tuple[int, int]:
        ev = cgroup.create_group(os.path.join(config.CGROUP_ROOT, "regress-swap"))
        try:
            with open(os.path.join(ev, "memory.max"), "w") as f:
                f.write("96M")
            if swap_disabled:
                with open(os.path.join(ev, "memory.swap.max"), "w") as f:
                    f.write("0")
            leaf = cgroup.create_leaf(ev, "child-swap")
            proc = subprocess.Popen(
                [sys.executable, "-c",
                 "a = bytearray(300*1024*1024)\n"
                 "for i in range(0, len(a), 4096): a[i] = 1\n"
                 "print('reached', flush=True)\n"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with open(os.path.join(leaf, "cgroup.procs"), "w") as f:
                f.write(str(proc.pid))
            proc.wait(timeout=120)
            killed = cgroup.oom_killed(ev)
            return proc.returncode, killed
        finally:
            cgroup.remove_tree(ev)

    rc_plain, oom_plain = run_with(swap_disabled=False)
    rc_swap, oom_swap = run_with(swap_disabled=True)

    print(f"        budget 96 MiB, child asks for 300 MiB")
    print(f"        without swap.max=0: rc={rc_plain:3}  oom_kill={int(oom_plain)}")
    print(f"        with    swap.max=0: rc={rc_swap:3}  oom_kill={int(oom_swap)}")

    check("without swap.max=0 the budget is NOT enforced", not oom_plain,
          "the child swaps instead of being killed -- this is why the README "
          "must tell callers to disable swap alongside memory.max")
    check("with swap.max=0 the budget IS enforced", oom_swap and rc_swap != 0,
          f"rc={rc_swap}")


# ---------------------------------------------------------------------------
def main() -> int:
    if os.geteuid() != 0:
        print("must run as root")
        return 1

    import unisolate
    unisolate.prepare()

    check_wait_blocks()
    check_every_parent_guarded()
    check_swap_gap()

    print()
    print("=" * 68)
    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    for f in FAILED:
        print(f"  FAILED: {f}")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())