"""What CPU budget makes compute allocation an interesting choice?

The question is not "how much is enough" -- it is "how much makes *different
strategies* both viable". A budget is interesting when:

  * no single strategy dominates every other one, and
  * at least three distinct approaches can finish a full game.

Every strategy below spends the same currency (CPU per game). What differs is
where it goes: a bigger network, more search, or a hand-written evaluator.

Measured inputs: forward passes from `probe_inference_wall.py`, node cost from
this file. Output: for each budget, which strategies survive and what each one
can afford.

Run from the repo root:

    python tools/dev/probe_cpu_tradeoff.py
"""

from __future__ import annotations

import time

SIZE = 15
MOVES = 225


# ── the cost of a search node ────────────────────────────────────────────────

def eval_board(board) -> float:
    """A hand-written evaluator: count runs of 1..4 for each side.

    This is the thing a "no network" strategy brings instead of a model. It
    has to be cheap enough to call at every leaf of a search.
    """
    score = 0.0
    for side, sign in ((1, 1.0), (2, -1.0)):
        for r in range(SIZE):
            for c in range(SIZE):
                if board[r][c] != side:
                    continue
                for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
                    rr, cc = r - dr, c - dc
                    if 0 <= rr < SIZE and 0 <= cc < SIZE and board[rr][cc] == side:
                        continue          # not the start of a run
                    length = 0
                    rr, cc = r, c
                    while (0 <= rr < SIZE and 0 <= cc < SIZE
                           and board[rr][cc] == side):
                        length += 1
                        rr += dr
                        cc += dc
                    if length >= 5:
                        score += sign * 1e6
                    elif length == 4:
                        score += sign * 1e3
                    elif length == 3:
                        score += sign * 50
                    elif length == 2:
                        score += sign * 5
    return score


def measure_node_cost() -> float:
    """Milliseconds for one eval + one move generation -- one search node."""
    board = [[0] * SIZE for _ in range(SIZE)]
    for i in range(40):
        board[3 + i // 15][i % 15] = 1 + (i % 2)
    start = time.perf_counter()
    rounds = 200
    for _ in range(rounds):
        eval_board(board)
        # Move generation: every empty square.
        moves = [(r, c) for r in range(SIZE) for c in range(SIZE) if board[r][c] == 0]
    return (time.perf_counter() - start) / rounds * 1000


# ── strategies ───────────────────────────────────────────────────────────────

def strategies(node_ms: float) -> list[dict]:
    """Each strategy: cost per move as a function of what it buys."""
    return [
        {
            "name": "hand-written eval + deep search",
            "desc": "no model; spend everything on search depth",
            "per_move": lambda s: node_ms * s,
            "unit": "nodes",
            "choices": [500, 2_000, 10_000, 50_000],
        },
        {
            "name": "tiny net (36 K) + search",
            "desc": "cheap policy head, rest on search",
            "per_move": lambda s: 1.8 + node_ms * s,
            "unit": "nodes",
            "choices": [0, 500, 2_000, 10_000],
        },
        {
            "name": "medium net (1.36 M), no search",
            "desc": "everything on inference, one forward pass",
            "per_move": lambda s: 15.4,
            "unit": "passes",
            "choices": [1],
        },
        {
            "name": "large net (5.4 M), no search",
            "desc": "the inference wall itself",
            "per_move": lambda s: 27.9,
            "unit": "passes",
            "choices": [1],
        },
        {
            "name": "medium net + shallow search",
            "desc": "a real model plus a little lookahead",
            "per_move": lambda s: 15.4 + node_ms * s,
            "unit": "nodes",
            "choices": [0, 200, 1_000],
        },
    ]


def main() -> int:
    node_ms = measure_node_cost()
    print("=" * 76)
    print("COST OF ONE SEARCH NODE")
    print("=" * 76)
    print(f"  {node_ms * 1000:.0f} us per node  (evaluator + move generation)")
    print(f"  -> ~{int(1000 / node_ms)} nodes per CPU-second")
    print(f"  a full game is {MOVES} moves, so one node per move costs "
          f"{node_ms * MOVES:.0f} ms of the budget")

    print()
    print("=" * 76)
    print("WHAT EACH STRATEGY COSTS FOR A FULL GAME")
    print("=" * 76)
    print(f"{'strategy':34} {'per move':>10} {'per game':>11}  needs cpuMs")
    print("-" * 76)

    for strat in strategies(node_ms):
        for choice in strat["choices"]:
            per_move = strat["per_move"](choice)
            per_game = per_move * MOVES
            label = f"{strat['name']}"
            if len(strat["choices"]) > 1:
                label += f"  [{choice} {strat['unit']}]"
            print(f"{label:34} {per_move:>9.2f}ms {per_game:>10.0f}ms "
                  f"{per_game:>10.0f}")

    print()
    print("=" * 76)
    print("WHICH BUDGET KEEPS MULTIPLE STRATEGIES ALIVE")
    print("=" * 76)

    budgets = [1_000, 3_000, 5_000, 10_000, 20_000, 30_000, 60_000, 120_000]
    print(f"{'cpuMs':>8}  strategies that finish a game")
    print("-" * 76)
    for budget in budgets:
        alive = []
        for strat in strategies(node_ms):
            # The cheapest configuration of this strategy.
            cheapest = min(strat["per_move"](c) for c in strat["choices"]) * MOVES
            if cheapest <= budget:
                alive.append(strat["name"])
        print(f"{budget:>8}  {len(alive)}  {', '.join(s.split('(')[0].strip() for s in alive)}")

    print()
    print("  A budget is *interesting* when several strategies fit but none")
    print("  can afford its most expensive setting -- that is where a player")
    print("  has to choose what to give up.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())