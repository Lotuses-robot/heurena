"""Drive the real gomoku judge with the C++ demo as one side.

Uses `tools/dev/renju_locally.py`'s approach: real player processes (the
compiled C++ demo on one side, the Python template on the other), a fake
sandbox, the real judge. No WSL, no cgroups.

    python tools/dev/cpp_demo_locally.py

Exits non-zero if the demo's moves are illegal or it fails to finish.
"""

import json
import os
import subprocess
import sys
import tempfile
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

#: Which pack to drive. Both ship a `demo.cpp` and the driver is otherwise
#: identical, so this is an env var rather than a flag:
#:
#:     DEMO_PACK=gomoku-reverse python tools/dev/cpp_demo_locally.py
PACK = os.path.join(ROOT, "problems", os.environ.get("DEMO_PACK", "gomoku"))
DEMO_CPP = os.path.join(PACK, "demo.cpp")


class Violation(Exception):
    def __init__(self, player, kind, message=""):
        self.player, self.kind = player, kind
        super().__init__(f"{player}: {kind}")


class ProcessPlayer:
    """A player process behind the handle interface the judge expects.

    `command` is a list, so the same class runs the compiled C++ demo and the
    Python template -- the judge does not care which, and that is the point of
    having a demo for each language.
    """

    def __init__(self, command, name):
        self.name = name
        self.proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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
    def __init__(self, commands):
        self.commands = commands
        self.outcome = None

    def spawn(self, *, name, files, command, limits):
        return ProcessPlayer(self.commands[name], name)

    def finish(self, outcome):
        self.outcome = outcome

    def close(self):
        pass


def build_demo() -> str:
    """Compile once, into a temp path, with the judge's own flags."""
    target = os.path.join(tempfile.gettempdir(), "heurena_demo_cpp")
    build = subprocess.run(
        ["g++", "-O2", "-std=c++17", "-o", target, DEMO_CPP],
        capture_output=True, text=True)
    if build.returncode != 0:
        print("the demo does not compile:", file=sys.stderr)
        print(build.stderr, file=sys.stderr)
        raise SystemExit(1)
    return target


def run_one(seed, cpp_side):
    """One game: the C++ demo on `cpp_side`, the Python template on the other."""
    binary = build_demo()
    # The opponent is the **pack's own** `demo.py`, not the shared test
    # template: the template is written for 15x15 and plays column 11 on an
    # 11x11 board, which the reverse judge correctly calls an illegal move.
    # Blaming the C++ demo for that would be the wrong conclusion.
    opponent = os.path.join(PACK, "demo.py")
    python = [sys.executable, "-u", opponent]
    commands = {"a": python, "b": python}
    commands[cpp_side] = [binary]

    box = FakeSandbox(commands)

    rpc = types.ModuleType("rpc_client")
    rpc.Sandbox = lambda: box
    rpc.Violation = Violation
    sys.modules["rpc_client"] = rpc

    # The sandbox ships these beside the judge.
    sandbox_src = os.path.abspath(os.path.join(
        ROOT, "..", "..", "heurena-execution", "heurena-sandbox", "src",
        "heurena_sandbox"))
    for module in ("languages", "rpc_client"):
        path = os.path.join(sandbox_src, module + ".py")
        if not os.path.isfile(path):
            print(f"missing {path}; the sandbox package is needed", file=sys.stderr)
            raise SystemExit(2)
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "languages", os.path.join(sandbox_src, "languages.py"))
    languages = importlib.util.module_from_spec(spec)
    sys.modules["languages"] = languages
    spec.loader.exec_module(languages)

    with open(os.path.join(PACK, "judge.py"), encoding="utf-8") as f:
        source = f.read()
    import ast
    tree = ast.parse(source)
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list):
            for index, statement in enumerate(body):
                if (isinstance(statement, ast.Expr)
                        and isinstance(statement.value, ast.Call)
                        and isinstance(statement.value.func, ast.Name)
                        and statement.value.func.id == "main"):
                    body[index] = ast.Pass()
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) is None:
            node.lineno = node.col_offset = node.end_lineno = node.end_col_offset = 0
    code = compile(ast.unparse(tree), "judge.py", "exec")

    sys.path.insert(0, PACK)
    module = types.ModuleType("judge")
    module.__file__ = os.path.join(PACK, "judge.py")
    exec(code, module.__dict__)

    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "heurena.json"), "w", encoding="utf-8") as f:
            json.dump({"seed": seed}, f)
        # The judge globs for `player_<side>.*`, so the suffixes matter.
        with open(os.path.join(tmp, "player_a.py"), "w", encoding="utf-8") as f:
            f.write("")
        with open(os.path.join(tmp, "player_b.py"), "w", encoding="utf-8") as f:
            f.write("")
        previous = os.getcwd()
        os.chdir(tmp)
        try:
            module.main()
        finally:
            os.chdir(previous)
    return box.outcome


def main() -> int:
    for cpp_side in ("a", "b"):
        for seed in ("seed-1", "seed-2"):
            outcome = run_one(seed, cpp_side)
            moves = outcome.get("moves") or []
            print(f"cpp={cpp_side} seed={seed}  result={outcome['result']:<8} "
                  f"reason={outcome['reason']:<18} moves={len(moves)}")
            if outcome["result"].endswith("violation"):
                print("  the demo was blamed:", json.dumps(outcome, ensure_ascii=False)[:400])
                return 1
            if len(moves) < 2:
                print("  the demo did not play")
                return 1
    print("\nthe C++ demo plays legal games on both sides")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())