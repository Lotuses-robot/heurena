"""Convert CRLF to LF for scripts that run under WSL."""
import sys

for path in sys.argv[1:]:
    with open(path, "rb") as f:
        data = f.read()
    fixed = data.replace(b"\r\n", b"\n")
    if fixed != data:
        with open(path, "wb") as f:
            f.write(fixed)
        print(f"fixed {path}")
    else:
        print(f"ok    {path}")