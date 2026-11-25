"""What does a 64 MiB upload cost in memory, at each layer of the server?

`body_of` does `await request.body()` with no cap, then `json.loads`. A 64 MiB
blob arriving base64-encoded passes through several full copies before it is
stored. This measures each one, because the server is a single event loop and
a spike blocks every other request.

Measured with the same Python the server runs (3.12, the .venv-win one).
"""

from __future__ import annotations

import base64
import gc
import json
import os
import sys
import tracemalloc

MiB = 1024 * 1024
SIZE = 64 * MiB


def peak_of(fn) -> tuple[int, object]:
    gc.collect()
    tracemalloc.start()
    result = fn()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return peak, result


def main() -> int:
    print("=" * 72)
    print(f"A {SIZE // MiB} MiB data.bin, through the request path")
    print("=" * 72)
    print()

    raw = os.urandom(SIZE)          # incompressible, like trained weights

    # 1. the client encodes it
    b64 = base64.b64encode(raw)
    print(f"  raw blob                      {len(raw) / MiB:8.1f} MiB")
    print(f"  base64 on the wire            {len(b64) / MiB:8.1f} MiB "
          f"({len(b64) / len(raw):.2f}x)")
    print()

    # 2. the server reads the body
    body = json.dumps({"code": "print(1)", "data": b64.decode()}).encode()
    print(f"  JSON request body             {len(body) / MiB:8.1f} MiB")
    print()

    # 3. json.loads -> str
    peak, parsed = peak_of(lambda: json.loads(body))
    print(f"  json.loads peak               {peak / MiB:8.1f} MiB")
    print("     (body bytes + the decoded str live at once)")
    del parsed, body
    gc.collect()

    # 4. base64 decode -> bytes
    text = b64.decode()
    peak, decoded = peak_of(lambda: base64.b64decode(text))
    print(f"  b64decode peak                {peak / MiB:8.1f} MiB")
    print("     (str + decoded bytes live at once)")
    del text, b64
    gc.collect()

    # 5. re-encode for the dispatch envelope
    peak, out = peak_of(lambda: base64.b64encode(decoded))
    print(f"  re-encode for dispatch peak   {peak / MiB:8.1f} MiB")
    print()
    del out, decoded, raw
    gc.collect()

    print("=" * 72)
    print("WHAT THIS MEANS")
    print("=" * 72)
    print("""
  The request path holds at least two full copies at its worst moment
  (the JSON string and the decoded bytes). At 64 MiB that is ~170 MiB of
  transient allocation on the event loop, per upload, before anything is
  stored.

  On this box the server shares memory with WSL (15.8 GB total, ~1.8 GB free
  observed), so a spike is not fatal -- but it is not free either, and two
  concurrent uploads double it.

  A cap on the request body is missing entirely (`body_of` has none); the
  size check today happens after parsing, in `put_submission`.
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())