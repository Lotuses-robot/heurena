"""What it costs to ship a real model through the current dispatch envelope.

A "neural network track" with real models means submissions of 20-50 MB
instead of 256 KB. Before deciding how much to relax, measure the price of
each option against the envelope the platform actually uses today.

The envelope is JSON: `files` is a map of name -> *string*. So bytes have to
become text, and the only portable encoding is base64 (4/3 expansion).

Run from the repo root:

    python tools/dev/probe_model_transport.py
"""

from __future__ import annotations

import base64
import json
import os
import pickle
import sqlite3
import time
import zlib

MB = 1024 * 1024


def human(n: int) -> str:
    return f"{n / MB:.1f} MB" if n >= MB else f"{n / 1024:.0f} KB"


def make_model(megabytes: float) -> bytes:
    """A payload of roughly the requested size, incompressible.

    Random bytes on purpose: real float32 weights compress *slightly*, but a
    measurement that assumes compression would understate the cost, and
    understating it is the wrong way to be wrong.
    """
    return os.urandom(int(megabytes * MB))


def time_it(label: str, fn, repeats: int = 5) -> tuple:
    best = float("inf")
    result = None
    for _ in range(repeats):
        start = time.perf_counter()
        result = fn()
        best = min(best, time.perf_counter() - start)
    print(f"  {label:38} {best * 1000:8.1f} ms")
    return best, result


def measure_transport() -> None:
    print("=" * 68)
    print("TRANSPORT -- what each encoding costs per dispatch")
    print("=" * 68)

    for size_mb in (1, 5, 20):
        raw = make_model(size_mb)
        print(f"\n  a {size_mb} MB model:")

        _, b64 = time_it("base64 encode", lambda: base64.b64encode(raw))
        print(f"    -> becomes {human(len(b64))} of text")

        envelope = {"evaluationId": "1", "key": "k", "files": {
            "judge.py": "x" * 2000,
            "player_a.py": "x" * 1000,
            "player_b.py": "x" * 1000,
            "model.b64": b64.decode(),
        }, "entry": "judge.py"}
        _, blob = time_it("json.dumps the whole envelope",
                          lambda: json.dumps(envelope))
        print(f"    -> the request body is {human(len(blob))}")

        _, parsed = time_it("json.loads on the sandbox side",
                            lambda: json.loads(blob))
        decode_best, decoded = time_it(
            "base64 decode on the sandbox side",
            lambda: base64.b64decode(parsed["files"]["model.b64"]))
        print(f"    -> round trip {'ok' if decoded == raw else 'CORRUPTED'}")

        # Ten dispatches per match is the design (a match is ten games).
        per_dispatch = decode_best
        print(f"    -> x10 dispatches per match: ~{per_dispatch * 10:.1f} s "
              f"of serialisation alone")


def measure_database() -> None:
    print("\n" + "=" * 68)
    print("STORAGE -- what it costs to keep a model in SQLite")
    print("=" * 68)
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE s (id INTEGER PRIMARY KEY, code TEXT)")
    conn.execute("CREATE TABLE b (id INTEGER PRIMARY KEY, blob BLOB)")

    for size_mb in (1, 20):
        raw = make_model(size_mb)
        b64 = base64.b64encode(raw)
        start = time.perf_counter()
        conn.execute("INSERT INTO s (code) VALUES (?)", (b64.decode(),))
        text_ms = (time.perf_counter() - start) * 1000
        start = time.perf_counter()
        conn.execute("INSERT INTO b (blob) VALUES (?)", (raw,))
        blob_ms = (time.perf_counter() - start) * 1000
        print(f"  {size_mb} MB:  TEXT(base64) {text_ms:7.1f} ms   "
              f"BLOB {blob_ms:7.1f} ms")
        print(f"           stored size: {human(len(b64))} vs {human(len(raw))}")

    print("\n  a submission is never deleted, so that cost is per submission,")
    print("  not per match. 100 submissions of 20 MB text = "
          f"{human(100 * 20 * MB * 4 // 3)}.")


def measure_alternatives() -> None:
    print("\n" + "=" * 68)
    print("ALTERNATIVES -- if the envelope must stay JSON")
    print("=" * 68)

    raw = make_model(20)
    print(f"  a 20 MB model:")

    start = time.perf_counter()
    packed = zlib.compress(raw, 6)
    print(f"    zlib level 6   {human(len(raw))} -> {human(len(packed))} "
          f"in {(time.perf_counter() - start) * 1000:.0f} ms")
    print(f"    (random bytes: this is the worst case. Real float32 weights")
    print(f"     compress ~10-20%, so this shows the floor, not a promise.)")

    # The option nobody wants to hear: keep the model out of the envelope.
    print("\n  the option that avoids all of the above:")
    print("    the submission is uploaded once; the sandbox fetches it by id")
    print("    -> envelope stays small, model travels once, cacheable")
    print("    -> but the sandbox must be able to reach the server for it,")
    print("       and the model outlives the evaluation directory")


def main() -> int:
    measure_transport()
    measure_database()
    measure_alternatives()

    print("\n" + "=" * 68)
    print("READ THIS BEFORE CHOOSING A NUMBER")
    print("=" * 68)
    print("  The current limit (256 KB of text) is not about bytes. It is")
    print("  about the envelope being JSON and the database column being")
    print("  TEXT. Raising the number without changing either just moves the")
    print("  cost into every dispatch.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())