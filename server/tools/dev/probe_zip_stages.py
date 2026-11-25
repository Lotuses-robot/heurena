"""The attacks that actually matter for *this* design.

The generic zip attacks (slip, absolute path, symlink) are handled by Python's
own extractor today. The ones that matter here are different, because the
design does not stop at extraction -- the files are then:

  1. stored in SQLite,
  2. shipped to a sandbox as a dispatch envelope,
  3. written into a tmpfs by the shim,
  4. read by a player program.

Each of those four stages is a place a payload can land. This probe attacks
the stages, not the archive.

Run from the repo root:

    python tools/dev/probe_zip_stages.py
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import tempfile
import zipfile

MB = 1024 * 1024


def stage_sqlite() -> None:
    print("=" * 74)
    print("S1. SQLITE -- a NUL byte and a huge text value")
    print("=" * 74)

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE s (id INTEGER PRIMARY KEY, code TEXT, bundle BLOB)")

    # A NUL byte inside a TEXT value survives SQLite but truncates anything
    # that treats it as a C string.
    payload = b"main.py\0print('hidden')"
    conn.execute("INSERT INTO s (bundle) VALUES (?)", (payload,))
    got = conn.execute("SELECT bundle FROM s WHERE id=1").fetchone()[0]
    print(f"  NUL byte round trip: {got == payload} ({len(got)} bytes)")

    # TEXT with a NUL: what does a reader see?
    conn.execute("INSERT INTO s (code) VALUES (?)", ("a\0b",))
    row = conn.execute("SELECT code, length(code) FROM s WHERE id=2").fetchone()
    print(f"  TEXT 'a\\0b' -> value={row[0]!r} length()={row[1]}")
    print("  -> SQLite's length() counts to the NUL; Python sees the whole")
    print("     string. Two readers, two answers.")

    # An entry name that is valid on Linux but not on Windows.
    weird = "con.py"           # reserved device name on Windows
    conn.execute("INSERT INTO s (code) VALUES (?)", (weird,))
    print(f"  a file named {weird!r} is legal on Linux, reserved on Windows")


def stage_json() -> None:
    print("\n" + "=" * 74)
    print("S2. DISPATCH ENVELOPE -- JSON has its own traps")
    print("=" * 74)

    # A lone surrogate: valid in Python str, not encodable as UTF-8.
    try:
        bad = json.dumps({"files": {"main.py": "x\ud800y"}})
        encoded = bad.encode("utf-8")
        print(f"  lone surrogate serialised: {len(encoded)} bytes")
    except UnicodeEncodeError as e:
        print(f"  lone surrogate: refused at encode -- {e}")
        print("  -> a filename or URL-supplied string with a surrogate")
        print("     kills the dispatch with an exception, not a 4xx")

    # Invalid UTF-8 in a file that claims to be text.
    raw = b"print('\xff\xfe')"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        print(f"  invalid UTF-8 in a .py: {e}")
        print("  -> if the design stores it as TEXT, the insert fails;")
        print("     if as BLOB, the judge gets bytes it cannot compile")

    # A very long single line: no size problem, but a reader problem.
    line = "a" * (2 * MB)
    print(f"  a {len(line) / MB:.1f} MB single line serialises to "
          f"{len(json.dumps(line)) / MB:.1f} MB of JSON")


def stage_filesystem() -> None:
    print("\n" + "=" * 74)
    print("S3. FILESYSTEM -- names that break on one platform and not another")
    print("=" * 74)

    names = [
        "main.py",
        "MAIN.PY",              # case-insensitive filesystem: collides with above
        "main.py ",             # trailing space: Windows strips it
        "main.py.",             # trailing dot: Windows strips it
        "a" * 200 + ".py",      # over most filesystems' 255-byte limit
        "main.py:stream",       # NTFS alternate data stream
        "‮main.py",        # right-to-left override
    ]
    for name in names:
        exists = None
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, name)
            try:
                with open(path, "wb") as f:
                    f.write(b"x")
                exists = os.path.exists(path)
                listed = os.listdir(d)
                print(f"  {name!r:24} -> created={exists}, listed as {listed}")
            except OSError as e:
                print(f"  {name!r:24} -> refused by the OS: {e.strerror}")


def stage_entry_resolution() -> None:
    print("\n" + "=" * 74)
    print("S4. ENTRY RESOLUTION -- which file does the judge actually run?")
    print("=" * 74)

    cases = [
        ("main.py", ["main.py"]),
        ("main.py", ["main.py", "MAIN.PY"]),
        ("main.py", ["main.py", "main.Py"]),
    ]
    for want, names in cases:
        exact = [n for n in names if n == want]
        casefold = [n for n in names if n.lower() == want.lower()]
        verdict = ("exactly one" if len(exact) == 1
                   else f"ambiguous: {casefold}" if len(casefold) > 1
                   else "missing")
        print(f"  want {want!r:10} have {names} -> {verdict}")

    print("  -> a case-insensitive match would let MAIN.PY shadow main.py")
    print("     on macOS/Windows and not on Linux. Compare exactly.")


def stage_path_traversal_in_names() -> None:
    print("\n" + "=" * 74)
    print("S5. NAMES THAT LOOK FLAT -- traversal without a slash")
    print("=" * 74)

    # On Windows, a backslash is a separator; on Linux it is a legal filename
    # character. So "a\\b.py" is one file on Linux and two path components on
    # Windows -- the same submission means different things per platform.
    for name in ("a\\b.py", "a/b.py", "a∕b.py", "a／b.py"):
        on_linux = "/" not in name and "\0" not in name
        print(f"  {name!r:14} linux-legal={on_linux} "
              f"windows-splits={'\\\\' in name}")


def stage_bomb_through_pipeline() -> None:
    print("\n" + "=" * 74)
    print("S6. WHAT A BOMB COSTS END TO END")
    print("=" * 74)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("weights.bin", b"\0" * (512 * MB))
    data = buf.getvalue()
    print(f"  upload: {len(data) / 1024:.0f} KB")
    print(f"  unpacked: 512 MB")

    # What each stage would do with it.
    print("  stage 1 store in SQLite : 512 MB written, no bound but disk")
    print("  stage 2 serialize to JSON: 683 MB of base64 in memory")
    print("  stage 3 sandbox receives : MAX_FILES_BYTES is 64 MB -> refused")
    print("  stage 4 shim writes tmpfs: tmpfs is RAM-backed -> OOM")
    print()
    print("  -> the sandbox's 64 MB cap saves stages 3-4, but only AFTER")
    print("     stages 1-2 have already paid for it. The byte cap on")
    print("     *unpacked* size has to happen at upload, not at dispatch.")


def main() -> int:
    stage_sqlite()
    stage_json()
    stage_filesystem()
    stage_entry_resolution()
    stage_path_traversal_in_names()
    stage_bomb_through_pipeline()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())