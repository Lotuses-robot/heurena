"""Pairing: draw near my rating, take the nearest, break ties by submission time.

Two properties matter and neither is obvious from the formula:

* The draw is unbounded. Occasionally it lands 600 points away, and that is
  what keeps a strong player from becoming unpickable; a clamped sigma would
  let the far end of the ladder stagnate.
* Ties are real. Ratings are integers and pools are small, so equal distances
  happen; without a tiebreak the result depends on list order.

`nearest` is separate from `pick_opponent` so the tiebreak can be tested
directly -- see the note in the tests about why a Gaussian draw cannot.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

SIGMA = 200


@dataclass(frozen=True)
class Candidate:
    user_id: int
    rating: int
    submitted_at: str  # ISO-8601; earliest wins ties


def nearest(candidates: list[Candidate], target: float) -> Candidate | None:
    """The candidate closest to `target`; ties go to the earliest submission.

    The final key is user_id so the result is fully determined even when two
    submissions share a timestamp -- which they can, at second resolution.
    """
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda c: (abs(c.rating - target), c.submitted_at, c.user_id),
    )


def pick_opponent(
    my_rating: int, candidates: list[Candidate], rng: random.Random
) -> Candidate | None:
    """L9 / L10.

    Returns None when the pool is empty: the caller keeps the match queued
    rather than failing, so a lone player's request is not rejected.

    `rng` is injected rather than module-level so tests are deterministic and
    so a future caller can record the draw for replay.
    """
    if not candidates:
        return None
    return nearest(candidates, rng.gauss(my_rating, SIGMA))