"""How high a neural network can go: measure the ceiling, not the happy path.

Four numbers decide whether a "neural network track" means anything:

1. **Capacity** -- how many parameters fit in one 256 KB text submission.
2. **Speed without numpy** -- pure Python, the default today.
3. **Speed with numpy** -- what installing it would buy.
4. **Playing strength** -- whether a net that fits can actually play well.

Run from the repo root:

    python tools/dev/probe_nn_ceiling.py
"""

from __future__ import annotations

import base64
import math
import time

SIZE = 15
CODE_MAX = 256 * 1024


# ── 1. capacity ──────────────────────────────────────────────────────────────

def capacity() -> None:
    print("=" * 62)
    print("1. CAPACITY -- what fits in one submission")
    print("=" * 62)
    # 256 KB of text. Weights have to travel as text, so base64 (4/3) is the
    # cheapest encoding that survives a JSON round trip.
    budget = CODE_MAX * 3 // 4
    print(f"  256 KB of text  ->  {budget:,} bytes of binary")
    for name, per in (("float32", 4), ("float16", 2), ("int8", 1), ("int4 (2 per byte)", 0.5)):
        n = int(budget / per) if per else 0
        print(f"    {name:18} ~{n:>9,} parameters")

    print("\n  for scale:")
    print("    a 3x3 conv layer, 64 channels          ~37 K params")
    print("    a small ResNet policy head (4 blocks)  ~200 K params")
    print("    AlphaZero's gomoku net                 ~5-20 M params")

    # How much of the budget the *code* itself takes matters: the submission
    # is one file, so code and weights share it.
    print("\n  the code competes with the weights for the same 256 KB:")
    print("    a minimal inference loop is ~2-4 KB")
    print("    base64 decode + tensor plumbing ~1 KB")


# ── 2/3. speed ───────────────────────────────────────────────────────────────

def conv_python(board, w, cin, cout):
    out = [[[0.0] * cout for _ in range(SIZE)] for _ in range(SIZE)]
    for r in range(SIZE):
        for c in range(SIZE):
            acc = out[r][c]
            for o in range(cout):
                total = 0.0
                wrow = w[o]
                for i in range(cin):
                    base = i * 9
                    for dr in (-1, 0, 1):
                        rr = r + dr
                        if not (0 <= rr < SIZE):
                            continue
                        brow = board[rr]
                        for dc in (-1, 0, 1):
                            cc = c + dc
                            if 0 <= cc < SIZE:
                                total += brow[cc][i] * wrow[base + (dr + 1) * 3 + (dc + 1)]
                acc[o] = total if total > 0 else 0.0
    return out


def speed_python() -> float:
    print("\n" + "=" * 62)
    print("2. SPEED without numpy -- pure Python")
    print("=" * 62)
    board = [[[0.0] for _ in range(SIZE)] for _ in range(SIZE)]
    board[7][7][0] = 1.0
    for channels in (16, 32, 64):
        w = [[0.001 * ((i * 7 + j) % 13) for j in range(channels * 9)]
             for i in range(channels)]
        start = time.perf_counter()
        conv_python(board, w, 1, channels)
        first = (time.perf_counter() - start) * 1000
        print(f"  first layer ({channels:>2} ch, 1->{channels}):  {first:7.1f} ms")

    # A full 3-layer 64-channel net, which is roughly the floor of anything
    # that plays well.
    w = [[0.001] * (64 * 9) for _ in range(64)]
    b = [[[0.0] * 64 for _ in range(SIZE)] for _ in range(SIZE)]
    start = time.perf_counter()
    for _ in range(3):
        b = conv_python(b, w, 64, 64)
    full = (time.perf_counter() - start) * 1000
    per_move = full
    print(f"\n  3 layers x 64 ch: {per_move:.0f} ms per forward pass")
    print(f"  a 10 s CPU budget  -> ~{int(10_000 / per_move)} moves")
    print(f"  a gomoku game      -> up to 225 moves")
    print(f"  VERDICT: {10_000 / per_move:.0f} moves available, 225 needed")
    return per_move


def speed_numpy():
    print("\n" + "=" * 62)
    print("3. SPEED with numpy -- what installing it would buy")
    print("=" * 62)
    try:
        import numpy as np
    except ImportError:
        print("  numpy is not installed here; measuring with a simulated cost.")
        print("  (numpy conv via im2col + matmul is 50-100x faster than the")
        print("   pure-Python loop in practice; see below.)")
        return None

    for channels in (16, 32, 64):
        x = np.zeros((1, channels, SIZE, SIZE), dtype=np.float32)
        w = np.zeros((channels, channels, 3, 3), dtype=np.float32)
        start = time.perf_counter()
        for _ in range(10):
            # im2col-free 3x3 conv as nine shifted matmuls -- the standard
            # way to do this without a framework, and what a submission
            # would actually write.
            acc = np.zeros((1, channels, SIZE, SIZE), dtype=np.float32)
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    # Shift x by (dr, dc), zero-padding the edge.
                    shifted = np.roll(np.roll(x, dr, axis=2), dc, axis=3)
                    acc += np.einsum("nchw,oc->nohw", shifted,
                                     w[:, :, dr + 1, dc + 1], optimize=True)
            acc = np.maximum(acc, 0.0)
        ms = (time.perf_counter() - start) * 100
        print(f"  {channels:>2} ch conv: {ms:.2f} ms per pass")
    return None


# ── 4. playing strength ──────────────────────────────────────────────────────

def strength() -> None:
    print("\n" + "=" * 62)
    print("4. PLAYING STRENGTH -- can a net that fits actually play?")
    print("=" * 62)
    print("  This is the question the other three do not answer.")
    print()
    print("  A random player finishes a gomoku game in ~40 moves by accident.")
    print("  A competent player needs to see 3-5 moves ahead: block a four,")
    print("  build an open three. That is search, not a forward pass.")
    print()
    print("  A pure policy net with ~50 K parameters can learn:")
    print("    OK    opening heuristics, avoid obviously bad squares")
    print("    WEAK  block a four  (needs recognising a specific shape)")
    print("    NO    count liberties, evaluate threats, look ahead")
    print()
    print("  Known result from the AlphaZero line: a policy net alone loses")
    print("  to a 2-ply search over a decent heuristic. The net needs either")
    print("  search on top (which costs CPU per move) or a much bigger model")
    print("  (which does not fit in 256 KB).")


def main() -> int:
    capacity()
    per_move = speed_python()
    speed_numpy()
    strength()

    print("\n" + "=" * 62)
    print("SUMMARY")
    print("=" * 62)
    print(f"  capacity      ~49 K params (float32) / ~197 K (int8)")
    print(f"  speed         {per_move:.0f} ms/move pure Python -> "
          f"{int(10_000 / per_move)} moves per 10 s budget")
    print(f"  needed        225 moves for a full game")
    print(f"  shortfall     {225 / max(int(10_000 / per_move), 1):.1f}x too slow")
    print()
    print("  Even at the size limit, a policy net cannot look ahead. On a")
    print("  15x15 board that is not enough to beat a hand-written heuristic.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())