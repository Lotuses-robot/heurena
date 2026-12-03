"""Elo: initial 1500, K=32, zero-sum.

The zero-sum property is the reason the formula is written the way it is. The
textbook version computes a delta for each player separately, which produces
+16 / -15 whenever the two roundings disagree.
"""

import unittest

from heurena_server.versus.rules.elo import INITIAL, K, new_ratings


class TestZeroSum(unittest.TestCase):
    def test_a_win_and_b_win_are_exact_mirrors(self):
        for ra, rb in [(1500, 1500), (1620, 1480), (1500, 1100), (2100, 1500)]:
            for result in ("a_win", "b_win", "draw"):
                with self.subTest(ra=ra, rb=rb, result=result):
                    a_after, b_after = new_ratings(ra, rb, result)
                    self.assertEqual(
                        (a_after - ra) + (b_after - rb),
                        0,
                        "the two deltas must cancel exactly",
                    )

    def test_swapping_the_players_swaps_the_deltas(self):
        # Not a symmetry the formula was chosen for, but a consequence worth
        # pinning: if it ever breaks, the sign somewhere is wrong.
        for result, mirror in [("a_win", "b_win"), ("b_win", "a_win")]:
            with self.subTest(result=result):
                a_after, b_after = new_ratings(1400, 1700, result)
                b_mirror, a_mirror = new_ratings(1700, 1400, mirror)
                self.assertEqual(a_after, a_mirror)
                self.assertEqual(b_after, b_mirror)


class TestMagnitude(unittest.TestCase):
    def test_equal_ratings_gives_half_k(self):
        a_after, b_after = new_ratings(INITIAL, INITIAL, "a_win")
        self.assertEqual(a_after - INITIAL, K // 2)
        self.assertEqual(b_after - INITIAL, -(K // 2))

    def test_equal_ratings_draw_moves_nobody(self):
        self.assertEqual(new_ratings(INITIAL, INITIAL, "draw"), (INITIAL, INITIAL))

    def test_underdog_gains_more(self):
        upset, _ = new_ratings(1400, 1700, "a_win")
        expected, _ = new_ratings(1700, 1400, "a_win")
        self.assertGreater(upset - 1400, expected - 1700)

    def test_favourite_gains_little(self):
        # 400 points apart: expected score ~0.909, so a win is worth about 3.
        a_after, _ = new_ratings(1900, 1500, "a_win")
        self.assertLessEqual(a_after - 1900, 5)
        self.assertGreaterEqual(a_after - 1900, 1)

    def test_draw_favours_the_underdog(self):
        # A draw is a better-than-expected result for the weaker player.
        a_after, b_after = new_ratings(1400, 1700, "draw")
        self.assertGreater(a_after, 1400)
        self.assertLess(b_after, 1700)


class TestRefusals(unittest.TestCase):
    def test_unknown_result_raises(self):
        with self.assertRaises(ValueError):
            new_ratings(1500, 1500, "a_violation")

    def test_negative_rating_raises(self):
        # Cannot arise from the arithmetic; a negative means a bug upstream.
        with self.assertRaises(ValueError):
            new_ratings(-1, 1500, "a_win")


if __name__ == "__main__":
    unittest.main()