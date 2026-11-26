"""Play a game where one side burns its CPU budget, through the real judge.

Not a unit test of `_refine` -- `tests/test_renju_limits.py` covers that. This
loads the pack's `judge.py` the way the driver does, plays against fake
handles, and prints the verdict the platform would settle. It exists to answer
one question end to end: does a submission that exceeds `cpuMs` lose a game,
or is it marked a violator and frozen out of the contest?

Run from the server directory:

    PYTHONPATH=src python tools/dev/check_cpu_verdict.py
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(SERVER, "tests"))

import judge_loader  # noqa: E402


def load_judge(pack: str):
    """The pack's `judge`, with `rpc_client` stubbed.

    `rpc_client.py` is not in a pack -- the sandbox copies it in beside the
    entry point at run time (`evaluation._copy_rpc_client`). `judge_loader`
    is what every other test uses to get a judge without a running sandbox.
    """
    return judge_loader.load_judge(pack)


class Handle:
    """What `play` sees: a player that answers until it is told to burn CPU.

    `burn` makes `read_line` return None without an end notice, which is what
    the driver reports when isolate killed the process for using too much CPU.
    """

    def __init__(self, *, burn=False, status=None, lines=()):
        self.burn = burn
        self.status = status
        self._lines = list(lines)
        self.written = []
        self.killed = False

    def write(self, line):
        self.written.append(line)

    def read_line(self, max_bytes=None):
        if self.burn:
            return None
        if self._lines:
            return self._lines.pop(0)
        return None

    def kill(self):
        self.killed = True

    def facts(self):
        if self.burn:
            return {"status": "cpu_exceeded", "cpuMs": 10000.0,
                    "wallMs": 12000.0, "memPeakKb": 1234,
                    "reason": "CPU limit exceeded", "stderrTail": ""}
        return {"status": self.status, "cpuMs": 100.0, "wallMs": 200.0,
                "memPeakKb": 900, "reason": "", "stderrTail": ""}


def main() -> int:

    failures = 0

    for pack in ("gomoku", "gomoku-reverse"):
        judge = load_judge(pack)

        # Side a answers one legal move and then burns out.
        a = Handle(burn=True)
        b = Handle()
        handles = {"a": a, "b": b}

        # Give b enough legal answers that play() never runs out of them.
        b._lines = ["move 7 7", "move 8 8", "move 9 9", "move 10 10"] * 50

        outcome = judge.play(handles, "b", "seed-for-the-check")
        outcome["players"] = {side: handle.facts()
                              for side, handle in handles.items()}
        judge._refine(outcome)

        print(f"=== {pack}")
        print(f"  result      {outcome.get('result')}")
        print(f"  reason      {outcome.get('reason')}")
        print(f"  violator    {outcome.get('violator')!r}")
        print(f"  deathStatus {outcome.get('deathStatus')}")

        # `black` is b, so a is white; a stopped answering, so b wins.
        if outcome.get("result") != "b_win":
            print(f"  FAIL: expected b_win, got {outcome.get('result')!r}")
            failures += 1
        if "violator" in outcome:
            print("  FAIL: a violator field means the submission gets frozen")
            failures += 1
        if outcome.get("reason") != "limit:cpu":
            print(f"  FAIL: the cause should still be named, got "
                  f"{outcome.get('reason')!r}")
            failures += 1

    print()
    if failures:
        print(f"{failures} check(s) failed")
        return 1
    print("a CPU-exhausted player loses the game and is not a violator")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())