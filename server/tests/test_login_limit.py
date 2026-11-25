"""The login limiter, on its own.

These use a fake clock rather than sleeping: the whole point of the window is
that it expires, and a test that waits five minutes to prove it will not be
run.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from heurena_server.core import login_limit  # noqa: E402


class LimiterCase(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.limiter = login_limit.LoginLimiter(
            attempts=3, window_seconds=60, block_seconds=30)
        self.limiter._now = lambda: self.now      # the clock is the test's

    def fail(self, key="1.2.3.4", times=1):
        for _ in range(times):
            self.limiter.record_failure(key)


class TestTheAllowance(LimiterCase):
    def test_under_the_limit_is_allowed(self):
        self.fail(times=2)
        self.assertIsNone(self.limiter.retry_after("1.2.3.4"))

    def test_reaching_the_limit_blocks(self):
        self.fail(times=3)
        wait = self.limiter.retry_after("1.2.3.4")
        self.assertIsNotNone(wait)
        self.assertGreater(wait, 0)

    def test_another_address_is_unaffected(self):
        """The whole reason this is per IP: one bad actor locks only itself."""
        self.fail(times=3)
        self.assertIsNone(self.limiter.retry_after("5.6.7.8"))


class TestTheWindows(LimiterCase):
    def test_the_block_expires(self):
        self.fail(times=3)
        self.now += 31
        self.assertIsNone(self.limiter.retry_after("1.2.3.4"))

    def test_attempts_age_out_of_the_window(self):
        self.fail(times=2)
        self.now += 61                     # both are now outside the window
        self.fail(times=2)                 # two more: still only two live
        self.assertIsNone(self.limiter.retry_after("1.2.3.4"))

    def test_being_over_the_limit_costs_a_block_not_just_a_refusal(self):
        """Without the block, an attacker pacing at exactly the limit is never
        slowed -- the oldest attempt ages out just as the next one arrives."""
        self.fail(times=3)
        self.now += 30                     # past the block, inside the window
        self.assertIsNone(self.limiter.retry_after("1.2.3.4"))
        self.fail(times=3)
        self.assertIsNotNone(self.limiter.retry_after("1.2.3.4"))


class TestSuccessClears(LimiterCase):
    def test_a_correct_password_forgets_the_failures(self):
        self.fail(times=2)
        self.limiter.record_success("1.2.3.4")
        self.fail(times=2)                 # two more, not four
        self.assertIsNone(self.limiter.retry_after("1.2.3.4"))


class TestSweep(LimiterCase):
    def test_dead_entries_are_dropped(self):
        self.fail("1.1.1.1", times=1)
        self.fail("2.2.2.2", times=3)      # blocked until t+30, window is 60
        self.assertEqual(self.limiter.size(), 2)

        # Inside the block: 1.1.1.1's attempt is still in the window too, so
        # neither entry is dead yet.
        self.now += 20
        self.limiter.sweep()
        self.assertEqual(self.limiter.size(), 2)

        # Past the block and past the window: both are dead.
        self.now += 50
        self.limiter.sweep()
        self.assertEqual(self.limiter.size(), 0)