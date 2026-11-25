#!/usr/bin/env python3
"""A stand-in compiler: reads a .py source, writes an executable copy.

Used by probe_phase_permissions.py so the test exercises the compile phase
without needing a real toolchain invocation. Kept as a real file because
embedding it as a string inside another script tripped over newline escaping
three times.
"""
import os
import sys

out = sys.argv[sys.argv.index("-o") + 1]
src = [a for a in sys.argv if a.endswith(".py")][0]

with open(src) as f:
    body = f.read()

with open(out, "w") as f:
    f.write("#!/usr/bin/env python3\n")
    f.write(body)
os.chmod(out, 0o555)