#!/usr/bin/env python3
"""Run every probe, in order, and report which failed.

Each probe is a separate script because each starts and stops its own server
on its own port; running them in one process would share a connection and a
global `PROBE_BASE`. This runner just shells out, so a failure in one does not
hide the results of the others.

    python tools/probes/run.py              # everything that needs no sandbox
    python tools/probes/run.py --only a c   # just the auth and dispatch probes

What is NOT here: `probe_real_violation.py` needs the real sandbox running,
and `flaky_wsl.py` stresses the loopback RST behaviour on Linux. Both are
documented in tools/probes/README.md and run by hand.
"""

import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

#: name -> (script, one-line purpose)
PROBES = {
    "a": ("probe_a_auth.py",
          "accounts, cookies, sessions"),
    "b": ("probe_b_packs.py",
          "packs: bad packs skipped, resources, endsAt, fingerprint"),
    "c": ("probe_c_dispatch.py",
          "dispatch: long poll, expiry, restart, two sandboxes"),
    "d": ("probe_d_violations.py",
          "violations: void, freeze, abort, the opponent survives"),
    "e": ("probe_e_ladder.py",
          "ladder: ten games, the freeze, frozen ladder is authoritative"),
    "g": ("probe_gate.py",
          "gate: two problems in parallel, one match per problem"),
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="+", choices=sorted(PROBES),
                        help="run only these")
    parser.add_argument("--python", default=sys.executable,
                        help="interpreter for the probes (the server uses the "
                             "same one)")
    args = parser.parse_args()

    chosen = args.only or sorted(PROBES)
    results = []
    for name in chosen:
        script, purpose = PROBES[name]
        print(f"\n{'=' * 70}\n{name.upper()}. {purpose}\n{'=' * 70}")
        started = time.time()
        completed = subprocess.run(
            [args.python, os.path.join(HERE, script)], cwd=os.path.dirname(HERE))
        results.append((name, completed.returncode, time.time() - started))

    print(f"\n{'=' * 70}\nsummary\n{'=' * 70}")
    failed = 0
    for name, code, elapsed in results:
        mark = "ok  " if code == 0 else "FAIL"
        if code != 0:
            failed += 1
        print(f"  {mark}  {name}  {PROBES[name][1]:<58} {elapsed:5.1f}s")
    print(f"\n{len(results) - failed}/{len(results)} probes passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())