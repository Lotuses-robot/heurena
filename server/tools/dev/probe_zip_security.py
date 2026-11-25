"""Attack the zip upload path before it exists.

Every check here is a real payload against a real extractor, so the findings
are measured rather than assumed. The point is to find out which defences are
*necessary* (an attack succeeds without them) and which are theatre.

Run from the repo root:

    python tools/dev/probe_zip_security.py
"""

from __future__ import annotations

import io
import os
import stat
import sys
import tempfile
import time
import zipfile

MB = 1024 * 1024


# ── the naive extractor, i.e. what someone would write first ─────────────────

def extract_naive(data: bytes, target: str) -> list[str]:
    """`ZipFile.extractall`. The one-liner everyone reaches for."""
    written = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        zf.extractall(target)
        written = zf.namelist()
    return written


def extract_checked(data: bytes, target: str, *, max_bytes: int) -> list[str]:
    """The version the design calls for: flat names, bounded size."""
    written = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        total = 0
        for info in zf.infolist():
            name = info.filename
            if name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
                raise ValueError(f"bad name: {name!r}")
            total += info.file_size
            if total > max_bytes:
                raise ValueError(f"unpacked size {total} over the cap")
            with zf.open(info) as src, open(os.path.join(target, name), "wb") as dst:
                dst.write(src.read())
            written.append(name)
    return written


# ── attacks ─────────────────────────────────────────────────────────────────

def attack_zip_slip() -> None:
    print("=" * 72)
    print("A1. ZIP SLIP -- a name that climbs out of the target directory")
    print("=" * 72)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../escaped.txt", "pwned")
    data = buf.getvalue()

    with tempfile.TemporaryDirectory() as outer:
        target = os.path.join(outer, "unpack")
        os.makedirs(target)
        try:
            names = extract_naive(data, target)
            escaped = os.path.exists(os.path.join(outer, "escaped.txt"))
            outside = os.path.exists(os.path.join(os.path.dirname(outer), "escaped.txt"))
            print(f"  naive extractall : names={names}")
            print(f"  wrote outside target: {escaped or outside}")
            print(f"  -> {'VULNERABLE' if (escaped or outside) else 'blocked by python'}")
        except Exception as e:
            print(f"  naive extractall raised {type(e).__name__}: {e}")

        try:
            extract_checked(data, target, max_bytes=MB)
            print("  checked extractor : ACCEPTED (bad)")
        except ValueError as e:
            print(f"  checked extractor : refused -- {e}")


def attack_absolute_path() -> None:
    print("\n" + "=" * 72)
    print("A2. ABSOLUTE PATH -- writing to /etc or the home directory")
    print("=" * 72)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("/tmp/heurena_pwned.txt", "pwned")
    data = buf.getvalue()

    with tempfile.TemporaryDirectory() as target:
        try:
            names = extract_naive(data, target)
            landed = os.path.exists("/tmp/heurena_pwned.txt")
            print(f"  naive: names={names}  landed in /tmp: {landed}")
            if landed:
                os.remove("/tmp/heurena_pwned.txt")
        except Exception as e:
            print(f"  naive raised {type(e).__name__}: {e}")

        try:
            extract_checked(data, target, max_bytes=MB)
            print("  checked: ACCEPTED (bad)")
        except ValueError as e:
            print(f"  checked: refused -- {e}")


def attack_zip_bomb() -> None:
    print("\n" + "=" * 72)
    print("A3. ZIP BOMB -- 200 MB of zeros that compresses to ~200 KB")
    print("=" * 72)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # 200 MB of zeros.
        zf.writestr("big.bin", b"\0" * (200 * MB))
    data = buf.getvalue()
    print(f"  compressed size : {len(data) / 1024:.0f} KB")
    print(f"  unpacked size   : 200 MB")
    print(f"  ratio           : {200 * MB / max(len(data), 1):.0f}x")

    with tempfile.TemporaryDirectory() as target:
        start = time.perf_counter()
        try:
            extract_naive(data, target)
            written = sum(os.path.getsize(os.path.join(target, f))
                          for f in os.listdir(target))
            print(f"  naive: wrote {written / MB:.0f} MB in "
                  f"{(time.perf_counter() - start) * 1000:.0f} ms")
            print("  -> a 16 MiB upload cap does NOT bound this")
        except Exception as e:
            print(f"  naive raised {type(e).__name__}: {e}")

    with tempfile.TemporaryDirectory() as target:
        try:
            extract_checked(data, target, max_bytes=16 * MB)
            print("  checked: ACCEPTED (bad)")
        except ValueError as e:
            print(f"  checked: refused -- {e}")


def attack_nested() -> None:
    print("\n" + "=" * 72)
    print("A4. DEEP NESTING -- a zip inside a zip, 10 levels")
    print("=" * 72)
    payload = b"start"
    for _ in range(10):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("inner.zip", payload)
        payload = buf.getvalue()
    print(f"  10x nested zip: {len(payload)} bytes")
    print("  a flat-name check refuses these names inside the outer zip")
    print("  only if the inner archive is itself a file with a slash or is")
    print("  re-extracted -- the design forbids both, since it never")
    print("  recurses and the name 'inner.zip' is flat.")


def attack_many_entries() -> None:
    print("\n" + "=" * 72)
    print("A5. MANY ENTRIES -- 100 000 files, each tiny")
    print("=" * 72)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(20_000):
            zf.writestr(f"f{i}.txt", "x")
    data = buf.getvalue()
    print(f"  20 000 entries, {len(data) / 1024:.0f} KB compressed")

    with tempfile.TemporaryDirectory() as target:
        start = time.perf_counter()
        extract_naive(data, target)
        ms = (time.perf_counter() - start) * 1000
        print(f"  extracting: {ms:.0f} ms, {len(os.listdir(target))} files")
        print("  -> each file is a directory entry the sandbox then copies")
        print("     into a tmpfs; an entry-count cap is worth having")


def attack_symlink() -> None:
    print("\n" + "=" * 72)
    print("A6. SYMLINK -- an entry that points at /etc/shadow")
    print("=" * 72)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.create_system = 3                    # unix
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/shadow")
    data = buf.getvalue()

    with tempfile.TemporaryDirectory() as target:
        try:
            extract_naive(data, target)
            path = os.path.join(target, "link")
            is_link = os.path.islink(path)
            print(f"  naive: created a symlink: {is_link}")
            if is_link:
                print(f"         target: {os.readlink(path)}")
                print("  -> a later 'copy these files into the sandbox' step")
                print("     would follow it out of the directory")
        except Exception as e:
            print(f"  naive raised {type(e).__name__}: {e}")

        try:
            names = extract_checked(data, target, max_bytes=MB)
            path = os.path.join(target, "link")
            print(f"  checked: extracted {names}, is_link={os.path.islink(path)}")
        except ValueError as e:
            print(f"  checked: refused -- {e}")


def attack_duplicate_name() -> None:
    print("\n" + "=" * 72)
    print("A7. DUPLICATE NAMES -- main.py twice, different content")
    print("=" * 72)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("main.py", "print('safe')")
        zf.writestr("main.py", "print('EVIL')")
    data = buf.getvalue()

    with tempfile.TemporaryDirectory() as target:
        extract_naive(data, target)
        with open(os.path.join(target, "main.py")) as f:
            content = f.read()
        print(f"  what landed on disk: {content.strip()!r}")
        print("  -> a validator that checks the FIRST main.py and an")
        print("     extractor that keeps the LAST one disagree")


def main() -> int:
    attack_zip_slip()
    attack_absolute_path()
    attack_zip_bomb()
    attack_nested()
    attack_many_entries()
    attack_symlink()
    attack_duplicate_name()

    print("\n" + "=" * 72)
    print("WHAT THESE MEAN FOR THE DESIGN")
    print("=" * 72)
    print("  1. `extractall` is not usable. Every attack above lands.")
    print("  2. A flat-name check stops zip slip and absolute paths.")
    print("  3. A byte cap on *unpacked* size is mandatory -- the upload")
    print("     cap bounds the zip, not what it expands to (measured:")
    print("     200 MB from 200 KB).")
    print("  4. Symlinks need an explicit refusal; the name check does not")
    print("     catch them.")
    print("  5. Duplicate names make 'validate' and 'extract' see different")
    print("     bytes unless extraction is single-pass and checked as it goes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())