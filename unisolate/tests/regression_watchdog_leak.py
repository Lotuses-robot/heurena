"""Reproduce the watchdog-per-evaluation leak reported after the multi-parent fix.

    sudo python3 tests/regression_watchdog_leak.py

Three problems, all introduced or exposed by making the watchdog per-subtree:

  1  Every evaluation with a new eval-id leaves one watchdog process behind.
     The process blocks on a death pipe and never checks whether its subtree
     still exists, so it lives until the HOST exits -- which for a 24/7
     sandbox is never. Measured by the reporter at 9.4 MB per evaluation,
     growing without bound.

  2  Restarting a dead watchdog overwrites self._write_fd without closing the
     old one, leaking a descriptor per restart.

  3  wait() can block forever if the supervisor thread dies before setting
     its event, because Handle.wait() now waits with no timeout.

Each check prints the measured numbers so the claim is visible, not asserted.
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

ROOT = "/sys/fs/cgroup/unisolate"


def check(label: str, ok: bool, detail: str = "") -> bool:
    (PASSED if ok else FAILED).append(label)
    print(f"{'[ok]  ' if ok else '[FAIL]'} {label}" + (f"\n        {detail}" if detail else ""))
    return ok


def watchdogs() -> list[tuple[int, int]]:
    """(pid, rss_kb) for every watchdog.py process on the machine."""
    found = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            cmdline = open(f"/proc/{pid}/cmdline", "rb").read().decode(errors="replace")
            if "watchdog.py" not in cmdline:
                continue
            for line in open(f"/proc/{pid}/status"):
                if line.startswith("VmRSS:"):
                    found.append((pid, int(line.split()[1])))
                    break
        except (OSError, ValueError):
            continue
    return found


def open_fds(pid: int) -> int:
    try:
        return len(os.listdir(f"/proc/{pid}/fd"))
    except OSError:
        return -1


# --- 1. the leak ----------------------------------------------------------
EVAL_HOST = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
import unisolate
from unisolate import cgroup, config

unisolate.prepare()
N = int(sys.argv[2])
for i in range(N):
    ev = cgroup.create_group(f"{config.CGROUP_ROOT}/leak-eval-{i}")
    with unisolate.spawn({"m.py": "print(1)"},
                         ["python3", "-u", "-I", "m.py"],
                         {"wallMs": 5000, "memMb": 64},
                         cgroup_parent=ev) as h:
        h.read(); h.wait()
    cgroup.remove_tree(ev)          # the evaluation is over and cleaned up
    print(f"EVAL {i} done", flush=True)
print("ALL DONE", flush=True)
time.sleep(30)                      # stay alive so the watchdog processes do
'''


def check_leak() -> None:
    print("\n" + "=" * 70)
    print("1. one evaluation after another must not accumulate watchdogs")
    print("=" * 70)

    before = watchdogs()
    print(f"        watchdogs before: {len(before)}  rss={sum(r for _, r in before)} KiB")

    host = subprocess.Popen([sys.executable, "-u", "-c", EVAL_HOST, SRC, "10"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True)
    try:
        deadline = time.monotonic() + 180
        done = False
        while time.monotonic() < deadline:
            line = host.stdout.readline()
            if line.startswith("ALL DONE"):
                done = True
                break
            if not line and host.poll() is not None:
                break
        if not done:
            check("10 evaluations completed", False, "host never reported ALL DONE")
            return

        # Give any self-terminating watchdog a moment to notice.
        time.sleep(2.0)
        during = watchdogs()
        grew = len(during) - len(before)
        rss = sum(r for _, r in during) - sum(r for _, r in before)

        print(f"        watchdogs after 10 evals: {len(during)}  "
              f"(+{grew}, +{rss} KiB)")
        check("10 finished evaluations leave no extra watchdog processes",
              grew <= 0,
              f"{grew} watchdog process(es) survived {10} completed and "
              f"cleaned-up evaluations, holding {rss} KiB. At 9.4 MB per "
              f"evaluation a 24/7 sandbox grows without bound.")
    finally:
        host.kill()
        host.wait(timeout=10)
        for i in range(10):
            from_path = os.path.join(ROOT, f"leak-eval-{i}")
            if os.path.isdir(from_path):
                _remove_tree(from_path)


def _remove_tree(path: str) -> None:
    import sys as _s
    _s.path.insert(0, SRC)
    from unisolate import cgroup
    cgroup.remove_tree(path)


# --- 2. fd leak on restart ------------------------------------------------
def check_fd_leak() -> None:
    print("\n" + "=" * 70)
    print("2. restarting a dead watchdog must not leak a descriptor")
    print("=" * 70)

    sys.path.insert(0, SRC)
    import unisolate
    from unisolate import _watchdog_host, cgroup, config

    unisolate.prepare()
    ev = cgroup.create_group(os.path.join(config.CGROUP_ROOT, "fd-leak"))
    try:
        with unisolate.spawn({"m.py": "print(1)"},
                             ["python3", "-u", "-I", "m.py"],
                             {"wallMs": 5000, "memMb": 64},
                             cgroup_parent=ev) as h:
            h.read(); h.wait()

        wd = _watchdog_host.current()
        start_fds = open_fds(os.getpid())

        for round_no in range(5):
            os.kill(wd.pid, signal.SIGKILL)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and wd.running:
                time.sleep(0.02)

            with unisolate.spawn({"m.py": "print(2)"},
                                 ["python3", "-u", "-I", "m.py"],
                                 {"wallMs": 5000, "memMb": 64},
                                 cgroup_parent=ev) as h:
                h.read(); h.wait()

        end_fds = open_fds(os.getpid())
        grew = end_fds - start_fds
        print(f"        fds before: {start_fds}  after 5 restarts: {end_fds}  (+{grew})")
        check("5 watchdog restarts leak no descriptors", grew <= 0,
              f"+{grew} descriptors across 5 restarts")
    finally:
        cgroup.remove_tree(ev)


# --- 3. wait() hang -------------------------------------------------------
def check_wait_hang() -> None:
    print("\n" + "=" * 70)
    print("3. wait() must not block forever if the supervisor thread dies")
    print("=" * 70)

    sys.path.insert(0, SRC)
    import threading
    import unisolate
    from unisolate import supervisor as sup

    unisolate.prepare()

    # Two separate guarantees, checked separately:
    #
    #   (a) an exception inside _reap does not prevent the event being set
    #   (b) if the event somehow never gets set, wait() raises instead of
    #       blocking forever
    #
    # (a) is what a real failure looks like: _reap touches a cgroup that may
    # have been removed underneath it. (b) is the belt-and-braces check in
    # Handle.wait(); it is only reachable if the thread disappears without
    # setting the event, so it is provoked directly.
    original_reap = sup.Supervisor._reap

    def explode(self):
        raise RuntimeError("simulated failure inside the reap")

    sup.Supervisor._reap = explode
    h = None
    try:
        # A child that exits immediately: the supervisor's _watch returns,
        # then its finally block calls the exploding _reap. With a
        # long-running child there would be nothing to observe within the
        # timeout -- _reap only runs once _watch is done.
        h = unisolate.spawn(
            {"m.py": "print('bye')"},
            ["python3", "-u", "-I", "m.py"],
            {"wallMs": 60_000, "memMb": 64})

        result = {}

        def do_wait():
            try:
                result["facts"] = h.wait()
            except BaseException as e:      # noqa: BLE001
                result["error"] = e

        t = threading.Thread(target=do_wait, daemon=True)
        t.start()
        t.join(timeout=8.0)
        blocked = t.is_alive()
        print(f"        (a) wait() blocked after 8 s with a failing _reap: {blocked}")
        if not blocked:
            print(f"            outcome: {result.get('facts') or result.get('error')}")
        check("a failing reap does not hang wait()", not blocked,
              "the finally block must still set the event" if blocked else "")
    finally:
        sup.Supervisor._reap = original_reap
        if h is not None:
            try:
                h.kill()
            except Exception:  # noqa: BLE001
                pass
            try:
                h.close()
            except Exception:  # noqa: BLE001
                pass

    # (b) provoke the unreachable branch: a supervisor whose event never fires.
    h = unisolate.spawn(
        {"m.py": "import time\ntime.sleep(20)"},
        ["python3", "-u", "-I", "m.py"],
        {"wallMs": 60_000, "memMb": 64})
    try:
        h._supervisor.finish = lambda timeout=None: None   # never waits
        h._supervisor._done.clear()                        # looks unfinished
        try:
            h.wait()
        except RuntimeError as e:
            check("wait() raises rather than blocking when the event never fires",
                  True, str(e)[:100])
        else:
            check("wait() raises rather than blocking when the event never fires",
                  False, "wait() returned normally; the guard is missing")
    finally:
        try:
            h.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
def main() -> int:
    if os.geteuid() != 0:
        print("must run as root")
        return 1

    check_leak()
    check_fd_leak()
    check_wait_hang()

    print()
    print("=" * 70)
    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    for f in FAILED:
        print(f"  FAILED: {f}")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())