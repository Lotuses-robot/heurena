"""Who to pair you with: draw near my rating, take the nearest.

The tiebreak is tested through `nearest` directly. Testing it through the
Gaussian draw cannot work: the draw is a float, so it lands exactly between
two integer ratings with probability zero. An earlier version of this file
tried that and the tie test silently passed for the wrong reason.

The distribution tests go through `pick_opponent`, because what matters there
is which candidate wins over many draws -- in particular that a far candidate
is still occasionally picked.
"""

import random
import unittest

from heurena_server.versus.rules.matchmaking import (
    Candidate,
    nearest,
    pick_opponent,
)


def cand(user_id, rating, submitted_at="2026-01-01T00:00:00Z"):
    return Candidate(user_id=user_id, rating=rating, submitted_at=submitted_at)


class TestNearest(unittest.TestCase):
    def test_empty_pool_returns_none(self):
        self.assertIsNone(nearest([], 1500.0))

    def test_closest_wins(self):
        pool = [cand(1, 1400), cand(2, 1510), cand(3, 1700)]
        self.assertEqual(nearest(pool, 1500.0).user_id, 2)

    def test_tie_goes_to_earliest_submission(self):
        early = cand(1, 1490, "2026-01-01T00:00:00Z")
        late = cand(2, 1510, "2026-02-01T00:00:00Z")
        for order in ([early, late], [late, early]):
            with self.subTest(order=[c.user_id for c in order]):
                self.assertEqual(nearest(order, 1500.0).user_id, 1)

    def test_tiebreak_is_independent_of_input_order(self):
        early = cand(2, 1520, "2026-01-01T00:00:00Z")
        late = cand(1, 1480, "2026-03-01T00:00:00Z")
        for order in ([early, late], [late, early]):
            with self.subTest(order=[c.user_id for c in order]):
                self.assertEqual(nearest(order, 1500.0).user_id, 2)

    def test_identical_rating_and_time_breaks_by_user_id(self):
        # Second-resolution timestamps collide in practice. Without a final
        # deterministic key the winner would depend on list order.
        a = cand(9, 1500, "2026-01-01T00:00:00Z")
        b = cand(3, 1500, "2026-01-01T00:00:00Z")
        for order in ([a, b], [b, a]):
            with self.subTest(order=[c.user_id for c in order]):
                self.assertEqual(nearest(order, 1500.0).user_id, 3)


class TestDistribution(unittest.TestCase):
    def test_empty_pool_returns_none(self):
        self.assertIsNone(pick_opponent(1500, [], random.Random(0)))

    def test_single_candidate_always_picked(self):
        only = cand(1, 2400)
        for seed in range(20):
            self.assertEqual(
                pick_opponent(1500, [only], random.Random(seed)).user_id, 1
            )

    def test_near_candidate_wins_most_draws(self):
        # Boundary between 1510 and 2100 is 1805. With mean 1500 and sigma 200,
        # P(draw < 1805) = Phi(305/200) ~ 0.94, so the near candidate wins
        # about 187 of 200. The floor of 170 is well below that and well above
        # a coin flip: it catches a wildly wrong sigma without being sensitive
        # to sampling.
        close, far = cand(1, 1510), cand(2, 2100)
        wins = sum(
            pick_opponent(1500, [close, far], random.Random(s)).user_id == 1
            for s in range(200)
        )
        self.assertGreater(wins, 170)

    def test_far_candidate_is_sometimes_picked(self):
        # The Gaussian is unbounded. If the far end were never picked, that
        # player's rating would stagnate and the ladder would ossify.
        close, far = cand(1, 1500), cand(2, 2100)
        wins = sum(
            pick_opponent(1500, [close, far], random.Random(s)).user_id == 2
            for s in range(200)
        )
        self.assertGreater(wins, 0)


if __name__ == "__main__":
    unittest.main()