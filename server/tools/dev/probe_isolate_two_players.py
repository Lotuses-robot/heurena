"""Can isolate run two players at once, with a judge relaying between them?

This is the one requirement that decides whether isolate is usable at all.
`isolate.1.txt` describes `--stdin=<file>` and `--stdout=<file>`, which is a
batch model -- one input, one output, process exits.

But when neither is given, isolate does not redirect: the child inherits the
caller's descriptors. So a parent can hold pipes to two isolates and relay
between them, which is exactly what Heurena's judge does.

The alternative -- which the previous research relied on -- is that it
already works. This measures it rather than assuming.

Run in WSL as root.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

BOX_A = 21
BOX_B = 22


def isolate_cmd(box: int, *args: str) -> list[str]:
    return ["isolate", f"--box-id={box}", *args]


def init_box(box: int) -> str:
    out = subprocess.run(isolate_cmd(box, "--init"), capture_output=True,
                         text=True, check=True)
    return out.stdout.strip()


def cleanup(box: int) -> None:
    subprocess.run(isolate_cmd(box, "--cleanup"), capture_output=True)


ECHO_PLAYER = r'''
import sys
while True:
    line = sys.stdin.readline()
    if not line:
        break
    line = line.strip()
    if line == "end":
        break
    print(f"got {line}", flush=True)
'''


def write_file(path: str, body: str) -> None:
    with open(path, "w") as f:
        f.write(body)


def main() -> int:
    boxes = (BOX_A, BOX_B)
    for b in boxes:
        cleanup(b)
    dirs = {b: init_box(b) for b in boxes}
    try:
        for b, d in dirs.items():
            write_file(os.path.join(d, "box", "player.py"), ECHO_PLAYER)
            os.chmod(os.path.join(d, "box", "player.py"), 0o755)

        print("=" * 74)
        print("TWO ISOLATE BOXES, ONE RELAYING PARENT")
        print("=" * 74)
        for b, d in dirs.items():
            print(f"  box {b}: {d}/box/player.py")

        # No --stdin/--stdout: the children inherit our pipes.
        handles = {}
        for b, d in dirs.items():
            p = subprocess.Popen(
                isolate_cmd(b, "--run", "--", "/usr/bin/python3", "player.py"),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1,
                cwd=os.path.join(d, "box"))
            handles[b] = p

        print()
        start = time.perf_counter()
        rounds = 0
        ok = True
        for i in range(3):
            # judge -> A
            handles[BOX_A].stdin.write(f"a{i}\n")
            handles[BOX_A].stdin.flush()
            a = handles[BOX_A].stdout.readline().strip()
            # A's answer relayed to B
            handles[BOX_B].stdin.write(f"b{i}\n")
            handles[BOX_B].stdin.flush()
            b = handles[BOX_B].stdout.readline().strip()
            rounds += 1
            print(f"  round {i}: A said {a!r}   B said {b!r}")
            if a != f"got a{i}" or b != f"got b{i}":
                ok = False
        elapsed = (time.perf_counter() - start) * 1000

        for bx, h in handles.items():
            try:
                h.stdin.write("end\n")
                h.stdin.flush()
                h.wait(timeout=10)
            except Exception:
                h.kill()

        print()
        print("=" * 74)
        print(f"RESULT: {rounds} rounds relayed, "
              f"{elapsed:.2f} ms total ({elapsed / rounds:.2f} ms/round)")
        print(f"        answers correct: {ok}")
        print("=" * 74)
        print("""
  If this works, isolate's batch-looking interface is not a limitation: with
  no --stdin/--stdout it just passes the descriptors through, and a parent
  can drive two sandboxes turn by turn.

  What it does NOT give: the two players cannot talk to each other directly.
  Every message goes through the judge -- which is what Heurena wants, since
  the judge has to see the moves to apply the rules.
""")
        return 0 if ok else 1
    finally:
        for b in boxes:
            cleanup(b)


if __name__ == "__main__":
    sys.exit(main())