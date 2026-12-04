"""Is /work really destroyed between two spawns?

RETIRED. This analysed unisolate's `shim.py`, which no longer exists: the
sandbox now hands processes to `isolate` through `isolate_runner.py`, and
`unisolate/` is gone from the repository (commit 6d23b4b). The question it
asked -- does the work dir survive between spawns -- is moot, because the
split-spawn design it was evaluating was replaced. Kept for the record only;
running it fails at the missing path.

The proposal is to split compile and run into two spawns, with the judge
pacing the time. That only works if the compiled artifact survives from the
first spawn to the second.

`shim.py:244` mounts a fresh tmpfs over the work dir on every spawn, so the
answer is almost certainly "no" -- but the mount is in a private mount
namespace, so what matters is whether the *underlying* directory keeps the
files.

This reads the sequence and states what would have to change, rather than
guessing from the mount call alone.
"""

from __future__ import annotations

import re

SHIM = (r"D:\Fatalis\Projects\heurena-execution\unisolate\src"
        r"\unisolate\shim.py")

with open(SHIM, encoding="utf-8") as f:
    lines = f.read().splitlines()

print("=" * 76)
print("WHAT HAPPENS TO THE WORK DIR, IN ORDER")
print("=" * 76)
for i, line in enumerate(lines, 1):
    if any(k in line for k in ("work_dir", "MS_PRIVATE", "tmpfs", "chdir")):
        print(f"  {i:4}  {line.strip()}")

print()
print("=" * 76)
print("THE THREE FACTS THAT DECIDE THIS")
print("=" * 76)
print("""
  1. `_mount(None, "/", None, MSG_RECURSIVE | MSG_PRIVATE)` makes the mount
     namespace private, so anything mounted inside is invisible outside.

  2. `_mount("none", work_dir, "tmpfs", ...)` puts a NEW empty tmpfs over the
     work dir. Files written before this line are not visible after it --
     they were never in the tmpfs.

  3. A tmpfs is freed when its last mount goes away. The spawn's namespace is
     torn down when the process exits, so the tmpfs -- and everything the
     compiler wrote into it -- is gone.

  So between spawn #1 (compile) and spawn #2 (run) nothing survives. A
  two-spawn design has to move the artifact out of the work dir, and every
  way of doing that crosses a boundary the cage exists to draw.
""")

print("=" * 76)
print("WHERE THE ARTIFACT COULD GO")
print("=" * 76)
print("""
  a. back through the judge: the compile spawn writes `prog`, the judge reads
     it over the RPC channel, and passes it to the run spawn as a file.
     -> needs a way to read a binary file out of the cage. There is none
        today: the protocol has write/read_line on stdin/stdout, and stdout
        carries the line protocol.

  b. a host directory shared between the two spawns: mount a real directory
     instead of a fresh tmpfs, on the first spawn only.
     -> the player then holds a writable, persistent directory on the host,
        visible to the next spawn. That is exactly the "arbitrary file write"
        the platform is trying to avoid.

  c. one spawn, two programs: keep today's single spawn and make the player
     process start as the compiler and `exec` into its own output.
     -> this is what `runner.py` already does.
""")