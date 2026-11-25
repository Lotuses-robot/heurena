"""How big is a trained net on disk, really? (corrected)

The first version of this probe modelled the policy head as a fully-connected
`225 x CH*225` layer. That is wrong: it costs `CH x 225 x 225` parameters --
for CH=128 that is 6.5M params on its own, dwarfing the conv body it sits on.

A policy head in a contestant's net is small: a 1x1 conv to a handful of
planes, then a 225-way projection. That is `CH*2*1 + 2*225*225`-ish, i.e.
tens of thousands of parameters, not millions.

This re-measures with a realistic head, and reports both the parameter count
and the bytes on disk in the four export formats a contestant might pick.

Run in WSL:

    python3 probe_model_export_size.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile

SCRIPT = '''
import io, sys
import numpy as np

CH = int(sys.argv[1])
LAYERS = int(sys.argv[2])
HEAD_PLANES = 2          # a small policy head, as AlphaZero-style nets use

rng = np.random.default_rng(0)

def w(shape, scale):
    # Trained weights are small and roughly gaussian; not uniform noise.
    return (rng.standard_normal(shape) * scale).astype(np.float32)

arrays = {}
arrays["stem_w"] = w((CH, 5, 3, 3), 0.09)            # 5 input planes
arrays["stem_b"] = w((CH,), 0.01)
for i in range(LAYERS):
    arrays[f"conv{i}_w"] = w((CH, CH, 3, 3), 0.05)
    arrays[f"conv{i}_b"] = w((CH,), 0.01)
# a 1x1 conv to HEAD_PLANES, then the 225-way projection
arrays["head_w"] = w((HEAD_PLANES, CH, 1, 1), 0.05)
arrays["head_b"] = w((HEAD_PLANES,), 0.01)
arrays["policy_w"] = w((225, HEAD_PLANES * 15 * 15), 0.01)
arrays["policy_b"] = w((225,), 0.01)
# a value head: scalar output
arrays["value_w"] = w((1, CH, 1, 1), 0.05)
arrays["value_b"] = w((1,), 0.01)
arrays["value_fc"] = w((1, 15 * 15), 0.01)

def size_of(save, **kw):
    buf = io.BytesIO()
    save(buf, **kw)
    return len(buf.getvalue())

plain32 = size_of(np.savez, **arrays)
comp32 = size_of(np.savez_compressed, **arrays)

half = {k: v.astype(np.float16) for k, v in arrays.items()}
plain16 = size_of(np.savez, **half)
comp16 = size_of(np.savez_compressed, **half)

params = sum(v.size for v in arrays.values())
print(f"{params} {plain32} {comp32} {plain16} {comp16}")
'''

MB = 1024 * 1024
CAPS = (16, 24, 32)

SHAPES = [
    ("64x6", 64, 6),
    ("128x10", 128, 10),
    ("192x12", 192, 12),
    ("256x16", 256, 16),
    ("384x20", 384, 20),
]


def measure(ch: int, layers: int):
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(SCRIPT)
        path = f.name
    try:
        p = subprocess.run([sys.executable, path, str(ch), str(layers)],
                           capture_output=True, text=True,
                           env={**os.environ, "OPENBLAS_NUM_THREADS": "1"},
                           timeout=900)
        if p.returncode != 0:
            print(p.stderr[-400:], file=sys.stderr)
            return None
        return tuple(int(x) for x in p.stdout.split())
    finally:
        os.unlink(path)


def main() -> int:
    print("=" * 90)
    print("MODEL SIZE ON DISK -- realistic head (1x1 conv + 225-way projection)")
    print("=" * 90)
    print()
    print(f"  {'shape':>9} {'params':>10} {'fp32':>8} {'fp32+z':>8} "
          f"{'fp16':>8} {'fp16+z':>8}  {'smallest that fits':>20}")
    print("  " + "-" * 86)

    rows = []
    for label, ch, layers in SHAPES:
        got = measure(ch, layers)
        if got is None:
            print(f"  {label:>9}  (failed)")
            continue
        params, p32, c32, p16, c16 = got
        rows.append((label, params, p32, c32, p16, c16))
        smallest = c16
        fits = []
        for cap in CAPS:
            if smallest <= cap * MB:
                fits.append(f"{cap} MiB")
        verdict = fits[0] if fits else f"needs {smallest/MB:.0f} MiB"
        print(f"  {label:>9} {params:10,} {p32/MB:7.1f}M {c32/MB:7.1f}M "
              f"{p16/MB:7.1f}M {c16/MB:7.1f}M  {verdict:>20}")

    print()
    print("=" * 90)
    print("WHAT THE CAP SHOULD BE")
    print("=" * 90)
    print("  fp16 + compressed is what a contestant who reads the statement")
    print("  will ship. Per shape, the bytes it needs:")
    print()
    for label, params, p32, c32, p16, c16 in rows:
        print(f"    {label:>9}  {params:9,} params -> {c16/MB:6.1f} MiB")
    print()
    for cap in CAPS:
        fits = [r[0] for r in rows if r[5] <= cap * MB]
        print(f"    cap {cap} MiB covers: {', '.join(fits) if fits else 'none'}")
    print()
    print("  fp32 compression barely helps (weights are near-incompressible")
    print("  gaussian noise). fp16 halves the bytes; that is the real lever.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())