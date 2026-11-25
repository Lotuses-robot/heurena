"""Can a neural network actually run as a submission? Measure the two limits.

Two numbers decide this:

1. **How big a model fits in a submission.** `code_max_bytes` is 256 KB of
   *text*. A submission is one text file, so the weights have to be encoded
   into it -- base64 costs 4/3, which leaves ~192 KB of binary.

2. **How fast pure-Python inference is.** The sandbox has no numpy and no
   torch (checked: both ModuleNotFoundError). A submission that needs them
   cannot run. So the question is whether a hand-written conv net finishes a
   move inside the player's CPU budget.

Run from the repo root:

    python tools/dev/probe_nn_feasibility.py
"""

from __future__ import annotations

import time

SIZE = 15


def conv3x3(board, weights, channels_in, channels_out):
    """One 3x3 convolution layer, pure Python.

    `board` is [SIZE][SIZE][channels_in], `weights` is
    [channels_out][channels_in * 9]. This is the honest inner loop: no
    libraries, no tricks -- exactly what a submission would have to write.
    """
    out = [[[0.0] * channels_out for _ in range(SIZE)] for _ in range(SIZE)]
    for r in range(SIZE):
        for c in range(SIZE):
            acc = out[r][c]
            for o in range(channels_out):
                total = 0.0
                w = weights[o]
                for i in range(channels_in):
                    base = i * 9
                    for dr in (-1, 0, 1):
                        rr = r + dr
                        if rr < 0 or rr >= SIZE:
                            continue
                        for dc in (-1, 0, 1):
                            cc = c + dc
                            if cc < 0 or cc >= SIZE:
                                continue
                            total += board[rr][cc][i] * w[base + (dr + 1) * 3 + (dc + 1)]
                acc[o] = total if total > 0 else 0.0     # ReLU
    return out


def main() -> int:
    print("submission budget: 256 KB of text\n")

    # --- 1. how many parameters fit -------------------------------------
    print("what fits in one submission")
    for dtype, bytes_per in (("float32", 4), ("float16", 2), ("int8", 1)):
        binary = 256 * 1024 * 3 // 4          # base64 expansion
        print(f"  {dtype:8} ~{binary // bytes_per:>8,} parameters")

    # --- 2. how slow inference is ---------------------------------------
    print("\npure-Python inference, one move")
    for channels in (8, 16, 32):
        weights = [[0.01 * ((i * 7 + j) % 13) for j in range(channels * 9)]
                   for i in range(channels)]
        board = [[[0.0] * 1 for _ in range(SIZE)] for _ in range(SIZE)]
        board[7][7][0] = 1.0

        start = time.perf_counter()
        out = conv3x3(board, weights, 1, channels)
        one_layer = (time.perf_counter() - start) * 1000

        params = channels * 9 + channels * channels * 9
        print(f"  {channels:>2} channels: {one_layer:7.0f} ms for the first layer "
              f"({params:,} params)")

    # --- 3. what a real net would cost ----------------------------------
    print("\nrough cost of a small policy net (3 conv layers, 32 channels)")
    weights = [[0.01] * (32 * 9) for _ in range(32)]
    board = [[[0.0] * 32 for _ in range(SIZE)] for _ in range(SIZE)]
    start = time.perf_counter()
    for _ in range(3):
        board = conv3x3(board, weights, 32, 32)
    three_layers = (time.perf_counter() - start) * 1000
    print(f"  {three_layers:.0f} ms per forward pass, pure Python")
    print(f"  a 10-second CPU budget allows ~{int(10_000 / max(three_layers, 1))} moves")
    print(f"  a gomoku game is up to 225 moves")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())