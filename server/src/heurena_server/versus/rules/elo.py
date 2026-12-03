"""Elo, initial 1500, K=32, zero-sum.

One delta, applied with two signs. Computing each player's delta separately is
what produces +16 / -15 when the two roundings disagree -- and they disagree
most of the time once the expected scores are not exactly 0.5.
"""

from __future__ import annotations

INITIAL = 1500
K = 32

_RESULTS = ("a_win", "b_win", "draw")
_SCORES = {"a_win": 1.0, "b_win": 0.0, "draw": 0.5}


def expected_score(rating: int, opponent: int) -> float:
    """Probability that `rating` beats `opponent`, on the standard 400-point scale."""
    return 1.0 / (1.0 + 10.0 ** ((opponent - rating) / 400.0))


def new_ratings(ra: int, rb: int, result: str) -> tuple[int, int]:
    """Return (a_after, b_after) for one decisive or drawn game.

    `result` must be one of a_win / b_win / draw. Violations and infrastructure
    failures never reach this function: a voided game updates no rating (L24),
    so the caller does not call it.

    Raises ValueError on an unknown result or a negative rating. Both mean the
    caller has a bug upstream; clamping would hide it.
    """
    if result not in _RESULTS:
        raise ValueError(f"unknown result: {result!r}")
    if ra < 0 or rb < 0:
        raise ValueError(f"negative rating: {ra}, {rb}")

    delta = round(K * (_SCORES[result] - expected_score(ra, rb)))
    return ra + delta, rb - delta