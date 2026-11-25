"""What is in a dispatch envelope today, byte for byte?

The envelope cap is 64 MiB (heurena-sandbox config.MAX_FILES_BYTES), counted
after base64 decode, once for the whole `files` map -- both players, the pack,
and `heurena.json` together.

If each player may ship a 64 MiB data.bin, the two of them alone are 128 MiB.
This measures the rest of the envelope so the arithmetic is exact.
"""

import json
import os
import sqlite3

SERVER = r"D:\Fatalis\Projects\Heurena\server"

conn = sqlite3.connect("file:C:/Users/robot/heurena-data/heurena.db?mode=ro",
                       uri=True, timeout=5)

tests = {}

print("=" * 74)
print("THE PACK SIDE (what the judge needs, sent once per dispatch)")
print("=" * 74)
for pid in ("gomoku", "gomoku-reverse"):
    d = os.path.join(SERVER, "problems", pid)
    total = 0
    parts = []
    for name in sorted(os.listdir(d)):
        path = os.path.join(d, name)
        if not os.path.isfile(path):
            continue
        size = os.path.getsize(path)
        total += size
        parts.append((name, size))
    print(f"  {pid:16} {total:8,} bytes")
    for name, size in parts:
        print(f"      {name:20} {size:8,}")
    tests[pid] = total

print()
print("=" * 74)
print("THE PLAYER SIDE (today: one source file each)")
print("=" * 74)
rows = list(conn.execute(
    "SELECT AVG(size_bytes), MAX(size_bytes) FROM submissions "
    "WHERE is_active = 1"))
avg, mx = rows[0]
print(f"  active submissions: average {avg or 0:,.0f} bytes, max {mx or 0:,}")
print()

print("=" * 74)
print("ENVELOPE ARITHMETIC")
print("=" * 74)
RPC = os.path.join(r"D:\Fatalis\Projects\heurena-execution\heurena-sandbox\src\heurena_sandbox")
extra = 0
for name in ("rpc_client.py", "languages.py"):
    p = os.path.join(RPC, name)
    if os.path.exists(p):
        s = os.path.getsize(p)
        extra += s
        print(f"  {name:20} {s:8,} bytes  (copied in after the envelope)")
print()

CAP = 64 << 20
print(f"  envelope cap                     {CAP:12,} bytes ({CAP >> 20} MiB)")
print()
for pid in ("gomoku", "gomoku-reverse"):
    pack = tests[pid]
    for model_mib in (0, 16, 24, 64):
        model = model_mib << 20
        players = 2 * (128 * 1024 + model)      # code + data.bin each
        total = pack + players + 64             # + heurena.json
        ok = "fits" if total <= CAP else f"** OVER by {(total-CAP)>>20} MiB **"
        print(f"  {pid:16} data.bin {model_mib:3} MiB each -> "
              f"envelope {total/2**20:7.1f} MiB   {ok}")
    print()

print("=" * 74)
print("WHAT THIS SAYS")
print("=" * 74)
print("""
  Two players each shipping a 64 MiB data.bin is 128 MiB in one envelope,
  before the pack is even counted. The cap is 64 MiB for the whole map.

  So `64 MiB per submission` cannot reach the sandbox as-is. One of these
  has to change:
     a. raise MAX_FILES_BYTES in the sandbox (a cross-repo deploy, and it
        also raises how much one evaluation may hold in tmpfs)
     b. lower the per-submission cap to about 28 MiB at the current envelope
     c. send data.bin out-of-band (a separate fetch the judge performs)
""")
conn.close()