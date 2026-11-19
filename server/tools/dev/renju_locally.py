"""Drive the real renju judge end to end, with real player processes.

The judge's `main()` needs a `Sandbox`; this stands one up. Players are real
subprocesses, everything else is a stub -- so the whole path runs: protocol,
rules, the `end` notice, the kill, the facts, the outcome shape. No WSL, no
unisolate, no cgroups, no server.

The real-sandbox version is `tools/probes/probe_renju.py`, which needs all
three. This one is for iterating on the rules: it runs in about a second.

    python tools/dev/renju_locally.py
"""

import json
import os
import subprocess
import sys
import tempfile
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PACK = os.path.join(ROOT, "problems", "gomoku")


class Violation(Exception):
    def __init__(self, player, kind, message=""):
        self.player, self.kind = player, kind
        super().__init__(f"{player}: {kind}")


class Player:
    """A real player process behind the handle interface the judge expects."""

    def __init__(self, code, name):
        self.name = name
        self.proc = subprocess.Popen(
            [sys.executable, "-u", "-c", code],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, bufsize=1)
        self.killed = False

    def write(self, text):
        if self.proc.poll() is not None:
            raise Violation(self.name, "child_gone")
        try:
            self.proc.stdin.write(text)
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            raise Violation(self.name, "child_gone") from None

    def read_line(self, max_bytes=64):
        line = self.proc.stdout.readline()
        return line.rstrip("\n") if line else None

    def kill(self):
        self.killed = True
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()

    def wait(self):
        code = self.proc.wait()
        # unisolate distinguishes "the caller killed it" (KILLED) from "it
        # ended on its own with a bad status" (NONZERO_EXIT). A bare
        # subprocess cannot: SIGKILL and a crash both show up as a nonzero
        # code. Recording which one happened here keeps the judge's reason
        # mapping honest -- otherwise every finished game would report
        # "crashed" because the judge kills both sides at the end.
        if self.killed:
            status = "killed"
        elif code == 0:
            status = "ok"
        else:
            status = "nonzero_exit"
        return {"status": status, "exitCode": code, "signal": None,
                "cpuMs": 0.0, "wallMs": 0.0, "memPeakKb": 0,
                "reason": "", "stderrTail": ""}


class FakeSandbox:
    """Enough of the `Sandbox` interface for `main()` to run."""

    def __init__(self, codes):
        self.codes = codes
        self.outcome = None

    def spawn(self, *, name, files, command, limits):
        return Player(self.codes[name], name)

    def finish(self, outcome):
        self.outcome = outcome

    def close(self):
        pass


ROW_PLAYER = '''\
import sys
SIZE = 15
ROW = 7


def read_line():
    line = sys.stdin.readline()
    if not line:
        raise SystemExit(0)
    return line.strip()


def main():
    header = read_line().split()
    colour = header[1] if len(header) > 1 else "black"
    my_turn = colour == "black"
    occupied = set()
    while True:
        if not my_turn:
            parts = read_line().split()
            if not parts:
                continue
            if parts[0] == "end":
                return
            if parts[0] == "move":
                r, c = int(parts[1]), int(parts[2])
                if r == ROW:
                    occupied.add(c)
            my_turn = True
            continue
        c = 0
        while c in occupied and c < SIZE:
            c += 1
        if c >= SIZE:
            print("pass", flush=True)
            my_turn = False
            continue
        occupied.add(c)
        print(f"move {ROW} {c}", flush=True)
        my_turn = False


main()
'''


def run_one(a_code, b_code, seed):
    """Exec the judge with a fake sandbox and run one game."""
    box = FakeSandbox({"a": a_code, "b": b_code})

    rpc = types.ModuleType("rpc_client")
    rpc.Sandbox = lambda: box
    rpc.Violation = Violation
    sys.modules["rpc_client"] = rpc

    with open(os.path.join(PACK, "judge.py"), encoding="utf-8") as f:
        source = f.read().rstrip()
    source = source[: -len("main()")]        # do not run it at import

    sys.path.insert(0, PACK)
    module = types.ModuleType("judge")
    module.__file__ = os.path.join(PACK, "judge.py")
    exec(compile(source, module.__file__, "exec"), module.__dict__)

    previous = os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "heurena.json"), "w", encoding="utf-8") as f:
            json.dump({"seed": seed}, f)
        # The judge reads the two players off disk, the way dispatch leaves
        # them next to it in the evaluation directory.
        with open(os.path.join(tmp, "player_a.py"), "w", encoding="utf-8") as f:
            f.write(a_code)
        with open(os.path.join(tmp, "player_b.py"), "w", encoding="utf-8") as f:
            f.write(b_code)
        os.chdir(tmp)
        try:
            module.main()
        finally:
            os.chdir(previous)
    return box.outcome


def main():
    template = open(os.path.join(ROOT, "tests", "fixtures", "gomoku",
                                 "template.py"), encoding="utf-8").read()

    for seed in ("seed-1", "seed-2", "seed-3", "seed-4"):
        outcome = run_one(ROW_PLAYER, template, seed)
        print(f"seed={seed}  black={outcome['black']}  "
              f"result={outcome['result']:<8} reason={outcome['reason']:<16} "
              f"moves={len(outcome['moves'])}")
        print("   row 7:", "".join(cell or "." for cell in outcome["board"][7]))
        print("   players:",
              {side: facts.get("status")
               for side, facts in outcome["players"].items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())