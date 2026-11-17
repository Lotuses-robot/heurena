"""Probe: does a failed spawn leak file descriptors?

    sudo python3 /tmp/probe_fd.py

The spawn cleanup path closes a fixed list of fds and closes spec_w / err_r
at the end of the happy path. Anything that raises between Popen and those
closes could leak. Measure rather than read.
"""

import os
import sys
import time

sys.path.insert(0, "/usr/local/lib/python3.12/dist-packages")
import unisolate


def fds() -> set[int]:
    return set(os.listdir("/proc/self/fd")) and {
        int(x) for x in os.listdir("/proc/self/fd")
    }


def main() -> int:
    unisolate.prepare()
    PY = ["python3", "-u", "-I", "m.py"]
    limits = {"wallMs": 5000, "memMb": 64}

    print("=== baseline ===")
    _ = unisolate.spawn({"m.py": "print(1)"}, PY, limits)
    h = _
    h.read(); h.wait(); h.close()
    time.sleep(0.2)
    base = fds()
    print(f"  open fds: {len(base)}")

    # 1. the shim fails during setup: it reports on the error fd and exits
    print("\n=== 20 failed setups (shim reports and exits) ===")
    before = len(fds())
    for i in range(20):
        try:
            unisolate.spawn({"m.py": "pass"}, ["/work/m.py"], limits)
        except Exception:
            pass
    time.sleep(0.3)
    after = len(fds())
    print(f"  fds {before} -> {after}  (delta {after - before})")

    # 2. the command cannot be resolved at all
    print("\n=== 20 unresolvable commands ===")
    before = len(fds())
    for i in range(20):
        try:
            unisolate.spawn({"m.py": "pass"}, ["not-a-real-program"], limits)
        except Exception:
            pass
    time.sleep(0.3)
    after = len(fds())
    print(f"  fds {before} -> {after}  (delta {after - before})")

    # 3. spawn with a huge spec, which the shim rejects after reading it
    print("\n=== 5 spawns with a spec that fails validation ===")
    before = len(fds())
    for i in range(5):
        try:
            unisolate.spawn({"a/b.py": "x"}, PY, limits)
        except Exception:
            pass
    time.sleep(0.3)
    after = len(fds())
    print(f"  fds {before} -> {after}  (delta {after - before})")

    # 4. many successful spawns
    print("\n=== 10 successful spawns, properly closed ===")
    before = len(fds())
    for i in range(10):
        with unisolate.spawn({"m.py": "print(1)"}, PY, limits) as h:
            h.read(); h.wait()
    time.sleep(0.3)
    after = len(fds())
    print(f"  fds {before} -> {after}  (delta {after - before})")

    leaked = after - before
    print()
    print(f"leaked across 10 successful spawns: {leaked}")
    return 0 if leaked <= 0 else 1


if __name__ == "__main__":
    sys.exit(main())