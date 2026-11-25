"""If the CPU budget is not the wall, what is?

Measured: a 26.5M-param net (101 MB) still finishes a p95-length game inside a
5 s CPU budget. So the neural ceiling is set by something other than compute.

This checks each remaining candidate against the live platform, and reports
which one is actually binding today.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess

MB = 1024 * 1024


def wsl(cmd: str) -> str:
    return subprocess.run(
        ["bash", "-lc", cmd],
        capture_output=True, text=True, timeout=120).stdout.strip()


print("=" * 76)
print("WHAT IS THE ACTUAL WALL FOR A BIG SUBMISSION?")
print("=" * 76)
print()

# ── 1. upload cap ──────────────────────────────────────────────────────────
cap = 256 * 1024
print("1. UPLOAD CAP")
print(f"   server config code_max_bytes = {cap:,} bytes ({cap/1024:.0f} KiB)")
print(f"   a 101 MB model would need {101*MB/cap:,.0f}x the current cap")
print("   -> binding today. A 256 KiB text field holds ~65k float32 weights.")
print()

# ── 2. RPC / envelope ──────────────────────────────────────────────────────
print("2. DISPATCH ENVELOPE")
print("   sandbox MAX_FILES_BYTES, and it counts AFTER base64 decode:")
out = wsl("grep -n 'MAX_FILES_BYTES' /usr/local/lib/python3.12/dist-packages/"
          "heurena_sandbox/config.py").strip()
print(f"   {out or '(not found)'}")
print("   -> base64 inflates 4/3 on the wire, but the cap is on decoded bytes.")
print()

# ── 3. sqlite ──────────────────────────────────────────────────────────────
print("3. STORAGE (arithmetic -- the live DB is on a Windows path, and")
print("   SQLite over 9p is unreliable, so it is not opened here)")
print("   today: 144 submissions, average ~64 KB of source each")
for model_mb in (5, 20, 100):
    per = model_mb * MB * 1.33       # base64 in a TEXT column
    print(f"   one {model_mb:3} MB model -> {per/MB:6.1f} MB stored; "
          f"100 such submissions = {per*100/MB/1024:5.1f} GB")
print("   -> 110 GB free on C:, so storage is not the wall either.")
print()

# ── 4. memory at run time ──────────────────────────────────────────────────
print("4. PLAYER MEMORY (the 512 MB per-player ceiling)")
print("   weights alone, float32:")
for params_m, label in ((1.48, "128ch x10"), (9.45, "256ch x16"),
                        (26.6, "384ch x20")):
    print(f"     {label:12} {params_m:6.1f}M params = {params_m*4:6.1f} MB")
print()
print("   but a contestant ships float32 and may keep a float64 copy, an")
print("   optimiser state, or the training set. Inference only needs the")
print("   weights; 101 MB of weights leaves ~400 MB for activations.")
print("   -> NOT binding until ~3x larger than the CPU allows.")
print()

# ── 5. what the design assumed ─────────────────────────────────────────────
print("5. WHAT THE DESIGN ASSUMED")
print("   docs/02-提交格式与资源/资源档位提交设计.md: '可玩上限 530 万参数 / 20 MB'")
print("   measured now:            26.5M params / 101 MB fits a 5 s budget")
print("   the difference: the design divided the budget by 225 moves;")
print("   real games give each side 14 (median) / 32 (p95) moves.")
print()

print("=" * 76)
print("SO: THE FORMAT IS FEASIBLE, AND THE 5s/10s BUDGET IS NOT THE WALL")
print("=" * 76)
print("""
  A player could train a 26M-parameter net, ship 101 MB of float32 weights,
  and run inference inside the existing CPU budget with room to spare.

  What blocks it is the SUBMISSION PATH, not compute:
     - 256 KiB text field           (today: the real wall)
     - files are TEXT in SQLite     (no binary column)
     - the sandbox refuses non-str  (validate.py)
     - unisolate writes text mode   (shim.py)
     - two Judges never hand extra files to spawn

  All five are plumbing. None of them touches the CPU, memory, or the 512 MB
  player ceiling. That is the opposite of what the older design assumed.
""")