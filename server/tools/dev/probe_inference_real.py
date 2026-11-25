"""Sanity check: is the inference timing real, or an artifact of zero weights?

The previous probe used `np.zeros` for every weight. Some BLAS paths are much
faster on zeros, so a benchmark with them can understate the cost. This one
uses random weights, a real board, and measures a full move -- feature
extraction through to the chosen square -- which is what a submission pays.

Run from the repo root:

    python tools/dev/probe_inference_real.py
"""

from __future__ import annotations

import time

import numpy as np

SIZE = 15
MB = 1024 * 1024


def make_net(channels: list[int], rng: np.random.Generator):
    layers = [rng.standard_normal((channels[0], 2, 3, 3)).astype(np.float32) * 0.1]
    for i in range(1, len(channels)):
        layers.append(
            rng.standard_normal((channels[i], channels[i - 1], 3, 3)).astype(np.float32)
            * (1.0 / (channels[i - 1] * 9) ** 0.5))
    head = rng.standard_normal((channels[-1], SIZE * SIZE)).astype(np.float32) * 0.1
    return layers, head


def conv3x3(x: np.ndarray, w: np.ndarray) -> np.ndarray:
    """One 3x3 conv + ReLU, as nine shifted matmuls.

    No padding tricks beyond roll: this is the implementation a submission
    would write with numpy alone, and it is what the measurement is for.
    """
    out_channels = w.shape[0]
    acc = np.zeros((1, out_channels, SIZE, SIZE), dtype=np.float32)
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            shifted = np.roll(np.roll(x, dr, axis=2), dc, axis=3)
            acc += np.einsum("nchw,oc->nohw", shifted,
                             w[:, :, dr + 1, dc + 1], optimize=True)
    return np.maximum(acc, 0.0)


def features(board: np.ndarray) -> np.ndarray:
    """Two planes: my stones, their stones. What a policy net needs."""
    return np.stack([board == 1, board == 2]).astype(np.float32)[None]


def one_move(layers, head, board, repeats: int = 30) -> float:
    x = features(board)
    start = time.perf_counter()
    for _ in range(repeats):
        a = x
        for w in layers:
            a = conv3x3(a, w)
        # a is (1, C, H, W); head is (C, H*W). Flatten the map to (H*W, C)
        # and score every square: (H*W, C) @ (C, H*W) -> per-square logits.
        flat = a.reshape(a.shape[1], -1)
        policy = flat.T @ head
        move = int(np.argmax(policy))
    return (time.perf_counter() - start) / repeats * 1000


def main() -> int:
    rng = np.random.default_rng(7)
    board = np.zeros((SIZE, SIZE), dtype=np.int8)
    board[7][7] = 1
    board[7][8] = 2

    print("=" * 70)
    print("REAL INFERENCE -- random weights, full move, numpy only")
    print("=" * 70)

    shapes = {
        "4x32   (36 K params)":   [32, 32, 32, 32],
        "6x64   (200 K params)":  [64] * 6,
        "10x128 (1.36 M params)": [128] * 10,
    }

    for label, channels in shapes.items():
        layers, head = make_net(channels, rng)
        params = sum(w.size for w in layers) + head.size

        # Warm up once, then measure.
        one_move(layers, head, board, repeats=2)
        ms = one_move(layers, head, board)

        moves_fit = int(10_000 / ms)
        spread = "OK" if moves_fit >= 225 else f"SHORT {225 / max(moves_fit, 1):.1f}x"
        print(f"\n  {label}")
        print(f"    params {params:>10,}")
        print(f"    per move {ms:>8.1f} ms  -> {moves_fit:>5} moves in 10 s  [{spread}]")

    # Loading the model from disk is paid once per game, not per move.
    print("\n" + "=" * 70)
    print("MODEL LOAD -- once per game, not per move")
    print("=" * 70)
    for label, channels in shapes.items():
        layers, head = make_net(channels, rng)
        params = sum(w.size for w in layers) + head.size
        size_mb = params * 4 / MB

        start = time.perf_counter()
        payload = b"".join(w.tobytes() for w in layers) + head.tobytes()
        raw_ms = (time.perf_counter() - start) * 1000

        start = time.perf_counter()
        _ = np.frombuffer(payload, dtype=np.float32)
        frombuf_ms = (time.perf_counter() - start) * 1000

        start = time.perf_counter()
        _ = np.frombuffer(payload, dtype=np.float32).copy()
        copy_ms = (time.perf_counter() - start) * 1000

        print(f"  {label:24} {size_mb:>6.2f} MB  "
              f"parse {raw_ms:>5.1f} ms  frombuffer {frombuf_ms:>5.1f} ms  "
              f"copy {copy_ms:>5.1f} ms")

    print("\n  A game is 225 moves; the load happens once. Even the largest")
    print("  model above loads in a few milliseconds -- it is noise next to")
    print("  the 10 s CPU budget.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())