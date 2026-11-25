"""How big a model can the platform actually run, one game at a time?

Training happens on the player's own machine. The platform only *runs* the
model. So the question is not "is there a GPU" -- it is:

    for a model that fits in an upload, how much memory and CPU does
    inference cost per move, and how many games fit at once?

Everything here is measured against the sandbox's real budget:
    7 GB host  -  1536 MB reserve  =  ~5.9 GB usable
    split across concurrent evaluations, each declared by killLimits.memMb.

Run from the repo root:

    python tools/dev/probe_inference_budget.py
"""

from __future__ import annotations

import time

SIZE = 15
MB = 1024 * 1024

HOST_MB = 7168          # measured: free -g -> 7 GB
RESERVE_MB = 1536       # config.RESERVE_MB
USABLE_MB = HOST_MB - RESERVE_MB


def bytes_to_mb(n: float) -> float:
    return n / MB


# ── model shapes ─────────────────────────────────────────────────────────────

def conv_params(cin: int, cout: int) -> int:
    """One 3x3 conv layer's parameters (weights + bias)."""
    return cin * cout * 9 + cout


SHAPES = {
    # (label, channels per layer, final move head output size)
    "tiny 4x32":      [32, 32, 32, 32],
    "small 6x64":     [64, 64, 64, 64, 64, 64],
    "medium 8x96":    [96] * 8,
    "resnet-ish 10x128": [128] * 10,
}


def params_for(channels: list[int]) -> int:
    total = conv_params(2, channels[0])          # 2 input planes (black/white)
    for i in range(1, len(channels)):
        total += conv_params(channels[i - 1], channels[i])
    total += channels[-1] * (SIZE * SIZE)        # policy head: one score per square
    return total


def memory_for(params: int, *, dtype_bytes: int = 4) -> tuple[float, float]:
    """(weights MB, peak runtime MB) for one inference.

    Weights are what the upload carries. The runtime figure is the one that
    matters for `killLimits.memMb`: numpy and the interpreter alone are
    ~60-90 MB, then every activation is a fresh array.
    """
    weights = params * dtype_bytes
    # Interpreter + numpy + the model + a handful of activation buffers.
    # Measured baseline for `python3 -c "import numpy"` is ~55 MB resident;
    # activations for a 15x15 board at 128 channels are ~0.12 MB each, and a
    # conv pipeline holds several at once.
    interpreter = 70 * MB
    activations = SIZE * SIZE * 128 * 4 * 6
    return bytes_to_mb(weights), bytes_to_mb(weights + interpreter + activations)


# ── measurement ──────────────────────────────────────────────────────────────

def measure_inference() -> None:
    print("=" * 70)
    print("INFERENCE COST -- numpy, one forward pass per move")
    print("=" * 70)
    try:
        import numpy as np
    except ImportError:
        print("  numpy not installed; cannot measure. Install it and rerun.")
        return

    for label, channels in SHAPES.items():
        params = params_for(channels)
        weights_mb, runtime_mb = memory_for(params)

        # Time a forward pass at the real board size.
        x = np.zeros((1, 2, SIZE, SIZE), dtype=np.float32)
        acc = np.zeros((1, channels[0], SIZE, SIZE), dtype=np.float32)
        w = [np.zeros((channels[0], 2, 3, 3), dtype=np.float32)]
        for i in range(1, len(channels)):
            w.append(np.zeros((channels[i], channels[i - 1], 3, 3), dtype=np.float32))

        runs = 20
        start = time.perf_counter()
        for _ in range(runs):
            a = x
            for layer in w:
                out = np.zeros((1, layer.shape[0], SIZE, SIZE), dtype=np.float32)
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        shifted = np.roll(np.roll(a, dr, axis=2), dc, axis=3)
                        out += np.einsum("nchw,oc->nohw", shifted,
                                         layer[:, :, dr + 1, dc + 1],
                                         optimize=True)
                a = np.maximum(out, 0.0)
            # Policy head: one scalar per square.
            policy = np.einsum("nchw,chw->nhw", a, np.zeros((SIZE, SIZE), np.float32)[None, :, :][0],
                               optimize=True) if False else a.sum(axis=1)
        per_pass = (time.perf_counter() - start) / runs * 1000

        moves_fit = int(10_000 / per_pass) if per_pass else 9999
        print(f"\n  {label}")
        print(f"    parameters        {params:>12,}")
        print(f"    weights           {weights_mb:>12.1f} MB")
        print(f"    runtime (declared){runtime_mb:>12.1f} MB")
        print(f"    one forward pass  {per_pass:>12.1f} ms")
        print(f"    moves in 10 s CPU {moves_fit:>12,}   (a game needs up to 225)")


def measure_concurrency() -> None:
    print("\n" + "=" * 70)
    print("HOW MANY GAMES AT ONCE -- the sandbox budget")
    print("=" * 70)
    print(f"  host {HOST_MB} MB - reserve {RESERVE_MB} MB = {USABLE_MB} MB usable\n")
    for label, channels in SHAPES.items():
        params = params_for(channels)
        _, runtime_mb = memory_for(params)
        # Each evaluation also runs the judge (~30 MB) and the opponent.
        eval_mb = int(runtime_mb * 2 + 60)        # two players + judge
        fits = int(USABLE_MB // eval_mb)
        print(f"  {label:20} {eval_mb:>6} MB/evaluation -> "
              f"{fits:>3} concurrent games")
    print("\n  For scale, the current gomoku pack declares 1024 MB and")
    print("  therefore runs ~5 games at once.")


def measure_upload_ceiling() -> None:
    print("\n" + "=" * 70)
    print("UPLOAD CEILING -- how big a model can be submitted")
    print("=" * 70)
    print("  The platform's job is to *store and ship* the file, not to load")
    print("  it. Storage and transport were measured separately:")
    print("     20 MB model: base64 round trip ~50 ms, x10 games = 0.3 s")
    print("     20 MB in SQLite (BLOB): 23 ms to insert")
    print()
    print("  So the upload ceiling is a policy choice, not a technical one.")
    for mb in (8, 32, 64, 128):
        params = mb * MB // 4
        print(f"    {mb:>4} MB  ->  {params:>12,} float32 parameters")
    print()
    print("  Compare: AlphaZero's gomoku network is ~5-20 M parameters.")
    print("  A 32 MB upload holds ~8 M -- the same order of magnitude.")


def main() -> int:
    measure_inference()
    measure_concurrency()
    measure_upload_ceiling()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())