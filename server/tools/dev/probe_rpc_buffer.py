"""Is the sandbox's line buffer quadratic? Measured, not inferred.

`heurena-sandbox/src/heurena_sandbox/rpc.py:212` reads

    self._buffer += chunk          # chunk is at most 64 KiB

`bytes` is immutable, so every `+=` copies the whole buffer. Reading N bytes
in 64 KiB chunks therefore copies 0 + 64K + 128K + ... = N^2 / (2 * 64K)
bytes. For a 160 MiB envelope that is a lot of copying -- and it happens on
the sandbox's read path, i.e. it delays every evaluation, not just the big
one.

This reproduces the same accumulation and measures it, then compares against
a `bytearray` (which appends in place).
"""

from __future__ import annotations

import time

MiB = 1024 * 1024
CHUNK = 65536


def with_bytes(total: int) -> float:
    """The current `rpc.py` shape: repeated `bytes += bytes`."""
    buf = b""
    chunk = b"x" * CHUNK
    start = time.perf_counter()
    for _ in range(total // CHUNK):
        buf += chunk
    return time.perf_counter() - start


def with_bytearray(total: int) -> float:
    """The fix: append in place, no copy per chunk."""
    buf = bytearray()
    chunk = b"x" * CHUNK
    start = time.perf_counter()
    for _ in range(total // CHUNK):
        buf.extend(chunk)
    return time.perf_counter() - start


def main() -> int:
    print("=" * 72)
    print("LINE-BUFFER ACCUMULATION: bytes += vs bytearray.extend")
    print("=" * 72)
    print(f"  chunk size: {CHUNK // 1024} KiB (the recv() size in rpc.py)")
    print()
    print(f"  {'total':>10} {'bytes +=':>12} {'bytearray':>12} {'ratio':>8}")
    print("  " + "-" * 46)

    for mib in (1, 4, 16, 64, 160):
        total = mib * MiB
        t_bytes = with_bytes(total)
        t_ba = with_bytearray(total)
        print(f"  {mib:7} MiB {t_bytes*1000:10.1f}ms {t_ba*1000:10.1f}ms "
              f"{t_bytes/max(t_ba,1e-9):7.1f}x")

    print()
    print("=" * 72)
    print("WHAT THIS MEANS")
    print("=" * 72)
    print("""
  If the ratio grows with size, the accumulation is quadratic: the cost of
  a 160 MiB envelope grows with the square of its size, not linearly.

  The fix is one line (`bytes` -> `bytearray`), but it is in the *other*
  repository, so it is a separate deploy with its own restart.
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())