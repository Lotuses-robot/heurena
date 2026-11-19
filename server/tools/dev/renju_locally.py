"""Drive the real renju judge with two real player processes.

No sandbox: the players are ordinary subprocesses wired to the judge's fake
handles. That tests the whole game loop -- protocol, rules, outcome shape --
without needing WSL, unisolate, or a server. The real-sandbox version is
`probe_renju.py`, which needs all three.

    python tools/dev/renju_locally.py
"""

import os
import subprocess
import sys
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PACK = os.path.join(ROOT, "problems", "gomoku")
sys.path.insert(0, PACK)


def load_judge():
    rpc = types.ModuleType("rpc_client")

    class Violation(Exception):
        def __init__(self, player, kind, message=""):
            self.player, self.kind = player, kind

    rpc.Sandbox = object
    rpc.Violation = Violation
    sys.modules["rpc_client"] = rpc

    with open(os.path.join(PACK, "judge.py"), encoding="utf-8") as f:
        source = f.read().rstrip()
    source = source[: -len("main()")]
    module = types.ModuleType("judge")
    module.__file__ = os.path.join(PACK, "judge.py")
    exec(compile(source, module.__file__, "exec"), module.__dict__)
    return module


class ProcHandle:
    """A player process behind the handle interface the judge expects."""

    def __init__(self, code):
        self.proc = subprocess.Popen(
            [sys.executable, "-u", "-c", code],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, bufsize=1)

    def write(self, text):
        self.proc.stdin.write(text)
        self.proc.stdin.flush()

    def read_line(self, max_bytes=64):
        line = self.proc.stdout.readline()
        return line.rstrip("\n") if line else None

    def kill(self):
        self.proc.kill()
        self.proc.wait()

    def wait(self):
        self.proc.wait()
        return {"status": "ok", "exitCode": 0, "signal": None, "cpuMs": 0,
                "wallMs": 0, "memPeakKb": 0, "reason": "", "stderrTail": ""}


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


def main():
    judge = load_judge()
    template = open(os.path.join(ROOT, "tests", "fixtures", "gomoku",
                                 "template.py"), encoding="utf-8").read()

    for black in ("a", "b"):
        other = "b" if black == "a" else "a"
        handles = {black: ProcHandle(ROW_PLAYER), other: ProcHandle(template)}
        outcome = judge.play(handles, black, "a-seed")
        for handle in handles.values():
            handle.kill()
        print(f"black={black}  result={outcome['result']:<8} "
              f"reason={outcome['reason']:<18} moves={len(outcome['moves'])}")
        print("   row 7:", "".join(cell or "." for cell in outcome["board"][7]))
        if "foul" in outcome:
            print("   foul:", outcome["foul"])
    return 0


if __name__ == "__main__":
    sys.exit(main())