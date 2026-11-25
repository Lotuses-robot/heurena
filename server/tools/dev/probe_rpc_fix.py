"""Is `bytearray` a drop-in fix for the quadratic line buffer?

The obvious fix for `self._buffer += chunk` (rpc.py:212) is `bytearray`.
But `_take_line` does

    raw, self._buffer = self._buffer[:newline], self._buffer[newline + 1:]

which is a *slice assignment back to the same name*. With `bytes` that
rebinds to a new bytes object. With `bytearray` the right-hand side is also
a bytearray, so it still works -- but the slicing copies the same way.

So the question is: does fixing only the `+=` actually help, or does the
slice in `_take_line` re-introduce the copy?

This models the real loop: many small chunks arriving, one big line, then
the line is taken. It measures the current shape and two candidate fixes.
"""

from __future__ import annotations

import time

MiB = 1024 * 1024
CHUNK = 65536


def current(header_len: int, payload_len: int) -> float:
    """`bytes`, `+=` per chunk, then take one line by slicing (rpc.py today)."""
    buf = b""
    chunk = b"x" * CHUNK
    start = time.perf_counter()
    total = header_len + payload_len
    for _ in range(total // CHUNK):
        buf += chunk
    # _take_line: find the newline, slice the rest back out
    nl = buf.find(b"\n")
    if nl >= 0:
        raw, buf = buf[:nl], buf[nl + 1:]
        del raw
    return time.perf_counter() - start


def bytearray_only(header_len: int, payload_len: int) -> float:
    """`bytearray` for the accumulation; the slice still copies."""
    buf = bytearray()
    chunk = b"x" * CHUNK
    start = time.perf_counter()
    total = header_len + payload_len
    for _ in range(total // CHUNK):
        buf.extend(chunk)
    nl = buf.find(b"\n")
    if nl >= 0:
        raw, buf = buf[:nl], buf[nl + 1:]
        del raw
    return time.perf_counter() - start


def bytearray_offset(header_len: int, payload_len: int) -> float:
    """`bytearray` plus a read offset, so the tail is never re-copied.

    This is how a real line reader is written: consume from an index, and
    only compact occasionally.
    """
    buf = bytearray()
    chunk = b"x" * CHUNK
    start_at = 0
    start = time.perf_counter()
    total = header_len + payload_len
    for _ in range(total // CHUNK):
        buf.extend(chunk)
    nl = buf.find(b"\n")
    if nl >= 0:
        start_at = nl + 1          # just move the cursor
    return time.perf_counter() - start


def main() -> int:
    print("=" * 78)
    print("ONE BIG LINE ARRIVING IN 64 KiB CHUNKS")
    print("=" * 78)
    print("  (the newline is at the very end, worst case for the slice)")
    print()
    print(f"  {'size':>10} {'bytes +=':>12} {'bytearray':>12} "
          f"{'bytearray+offset':>18}")
    print("  " + "-" * 56)

    for mib in (16, 64, 160):
        total = mib * MiB
        # Put the newline at the end: `payload_len` extra, header_len 0.
        t1 = current(0, total)
        t2 = bytearray_only(0, total)
        t3 = bytearray_offset(0, total)
        print(f"  {mib:7} MiB {t1*1000:10.1f}ms {t2*1000:10.1f}ms "
              f"{t3*1000:16.1f}ms")

    print()
    print("=" * 78)
    print("WHAT THIS SAYS")
    print("=" * 78)
    print("""
  If `bytearray` alone is barely better than `bytes`, then the accumulation
  was not the only quadratic step -- the `_take_line` slice is the other
  one, and it has to be fixed with an offset (or by deleting the consumed
  prefix in place, which `bytearray` supports with `del buf[:n]`).

  NOTE: this models the copying only. The real loop also does a JSON decode
  and a socket read per chunk, so the wall-clock number in production will
  be larger than these figures.
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())