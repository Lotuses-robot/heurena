"""Where does the inference wall actually sit?

The question "how big an upload should we allow" is usually answered by looking
at storage. That is the wrong axis: a model has to run 225 times per game
inside a 10-second CPU budget. Past some size, the model is *uploadable but
unplayable*.

This walks the size curve until the budget runs out, so the answer is a
measured wall rather than a guess.

Run from the repo root:

    python tools/dev/probe_inference_wall.py
"""

from __future__ import annotations

import time

import numpy as np

SIZE = 15
MB = 1024 * 1024
CPU_BUDGET_MS = 10_000
MOVES_PER_GAME = 225


def conv3x3(x, w):
    out_channels = w.shape[0]
    acc = np.zeros((1, out_channels, SIZE, SIZE), dtype=np.float32)
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            shifted = np.roll(np.roll(x, dr, axis=2), dc, axis=3)
            acc += np.einsum("nchw,oc->nohw", shifted,
                             w[:, :, dr + 1, dc + 1], optimize=True)
    return np.maximum(acc, 0.0)


def make(channels, rng):
    layers = [rng.standard_normal((channels[0], 2, 3, 3)).astype(np.float32) * 0.1]
    for i in range(1, len(channels)):
        scale = 1.0 / (channels[i - 1] * 9) ** 0.5
        layers.append(
            rng.standard_normal((channels[i], channels[i - 1], 3, 3)).astype(np.float32) * scale)
    head = rng.standard_normal((channels[-1], SIZE * SIZE)).astype(np.float32) * 0.1
    return layers, head


def per_move_ms(layers, head, repeats=5):
    board = np.zeros((SIZE, SIZE), dtype=np.int8)
    board[7][7] = 1
    x = np.stack([board == 1, board == 2]).astype(np.float32)[None]
    for _ in range(2):
        a = x
        for w in layers:
            a = conv3x3(a, w)
        _ = a.reshape(a.shape[1], -1).T @ head
    start = time.perf_counter()
    for _ in range(repeats):
        a = x
        for w in layers:
            a = conv3x3(a, w)
        _ = a.reshape(a.shape[1], -1).T @ head
    return (time.perf_counter() - start) / repeats * 1000


def main() -> int:
    rng = np.random.default_rng(11)

    # Depth and width both grow, which is how a real net scales.
    ladder = [
        ("4x32",    [32] * 4),
        ("6x64",    [64] * 6),
        ("10x128",  [128] * 10),
        ("10x256",  [256] * 10),
        ("10x384",  [384] * 10),
        ("12x512",  [512] * 12),
        ("12x768",  [768] * 12),
    ]

    print("=" * 74)
    print("THE WALL -- model size vs moves available in a 10 s CPU budget")
    print("=" * 74)
    print(f"{'shape':10} {'params':>12} {'weights':>9} {'ms/move':>9} "
          f"{'moves':>7}  verdict")
    print("-" * 74)

    wall = None
    for label, channels in ladder:
        layers, head = make(channels, rng)
        params = sum(w.size for w in layers) + head.size
        weights_mb = params * 4 / MB
        ms = per_move_ms(layers, head)
        moves = int(CPU_BUDGET_MS / ms)
        ok = moves >= MOVES_PER_GAME
        if not ok and wall is None:
            wall = (label, params, weights_mb, ms)
        verdict = "plays a full game" if ok else f"SHORT {moves}/{MOVES_PER_GAME}"
        print(f"{label:10} {params:>12,} {weights_mb:>8.1f}M {ms:>8.1f} "
              f"{moves:>7,}  {verdict}")

    print()
    if wall:
        label, params, weights_mb, ms = wall
        print(f"  the wall is between the last passing shape and {label}")
        print(f"  ({params:,} params, {weights_mb:.0f} MB of weights, {ms:.0f} ms/move)")

    print()
    print("=" * 74)
    print("WHAT THIS MEANS FOR AN UPLOAD LIMIT")
    print("=" * 74)
    print("  The upload limit and the playable limit are different numbers.")
    print("  Raising the upload past the playable wall lets a player submit a")
    print("  model that cannot finish a game -- the platform would accept it,")
    print("  then every match would be a timeout.")
    print()
    print("  int8 quantisation halves the weights but not the compute, so it")
    print("  buys upload headroom, not speed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())