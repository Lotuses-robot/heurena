"""Unit tests for the pieces that do not need root: pure logic and constants.

Run anywhere:

    python3 -m unittest discover -s unisolate/tests -v

Tests that touch cgroupfs, /work or the uid pool live in the other files and
require root in WSL -- see unisolate/CLAUDE.md.
"""

import importlib
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from unisolate import config, errors, uidpool


class TestConfig(unittest.TestCase):
    def test_pool_range_is_contiguous(self):
        """BASE + SIZE - 1 == MAX. Two independent knobs would allow a gap."""
        self.assertEqual(config.POOL_UID_MAX, config.POOL_UID_BASE + config.POOL_SIZE - 1)

    def test_pool_starts_above_uid_max(self):
        """Ubuntu's login.defs caps UID_MAX at 60000; we must start above it."""
        self.assertGreater(config.POOL_UID_BASE, 60000)

    def test_pool_below_dynamic_user_range(self):
        """systemd DynamicUser allocates from 61184 up."""
        self.assertLess(config.POOL_UID_MAX, 61184)

    def test_fixed_env_is_a_whitelist(self):
        """Exactly four variables, and no UNISOLATE_* leaks into the child."""
        self.assertEqual(set(config.FIXED_ENV), {"PATH", "LANG", "HOME", "TMPDIR"})
        self.assertFalse(any(k.startswith("UNISOLATE_") for k in config.FIXED_ENV))

    def test_home_follows_work_dir(self):
        """If WORK_DIR is overridden, HOME must move with it."""
        self.assertEqual(config.FIXED_ENV["HOME"], config.WORK_DIR)

    def test_mask_list_is_the_agreed_five(self):
        """Loosening this list is a different product, not a deployment tweak."""
        self.assertEqual(set(config.MASK_DIRS), {"/mnt", "/root", "/home", "/tmp", "/dev/shm"})

    def test_bad_env_int_is_rejected_loudly(self):
        os.environ["UNISOLATE_POOL_SIZE"] = "lots"
        try:
            with self.assertRaises(ValueError):
                importlib.reload(config)
        finally:
            del os.environ["UNISOLATE_POOL_SIZE"]
            importlib.reload(config)


class TestUidPoolNames(unittest.TestCase):
    def test_names_are_zero_padded(self):
        self.assertEqual(uidpool.slot_name(0), "unisolate-r00")
        self.assertEqual(uidpool.slot_name(7), "unisolate-r07")
        self.assertEqual(uidpool.slot_name(15), "unisolate-r15")
        self.assertEqual(uidpool.slot_name(config.POOL_SIZE - 1),
                         f"unisolate-r{config.POOL_SIZE - 1:02d}")

    def test_slot_uid_matches_index(self):
        """Index i maps to BASE + i, and the last index lands on the max."""
        self.assertEqual(uidpool.slot_uid(0), config.POOL_UID_BASE)
        self.assertEqual(uidpool.slot_uid(config.POOL_SIZE - 1), config.POOL_UID_MAX)

    def test_all_slots_size(self):
        self.assertEqual(len(uidpool.all_slots()), config.POOL_SIZE)

    def test_uid_and_gid_are_the_same_number(self):
        """A shared gid would leave the group half of the isolation open."""
        for _, uid, gid in uidpool.all_slots():
            self.assertEqual(uid, gid)

    def test_names_are_unique(self):
        names = [n for n, _, _ in uidpool.all_slots()]
        self.assertEqual(len(names), len(set(names)))


class TestBorrowing(unittest.TestCase):
    def setUp(self):
        self.pool = uidpool.UidPool()
        # Skip prepare() (it needs root); set the free list directly.
        self.pool._free = uidpool.all_slots()
        self.pool._prepared = True

    def tearDown(self):
        importlib.reload(config)

    def test_borrow_returns_distinct_slots(self):
        seen = {self.pool.borrow() for _ in range(config.POOL_SIZE)}
        self.assertEqual(len(seen), config.POOL_SIZE)

    def test_exhaustion_is_a_clean_error(self):
        for _ in range(config.POOL_SIZE):
            self.pool.borrow()
        with self.assertRaises(errors.SpawnError) as ctx:
            self.pool.borrow()
        self.assertEqual(ctx.exception.reason, "no_free_uid")

    def test_release_makes_it_available_again(self):
        slot = self.pool.borrow()
        self.pool.release(slot)
        self.assertEqual(self.pool.borrow(), slot)

    def test_double_release_does_not_duplicate(self):
        slot = self.pool.borrow()
        self.pool.release(slot)
        self.pool.release(slot)
        self.assertEqual(self.pool.available, config.POOL_SIZE)

    def test_borrow_before_prepare_is_a_programming_error(self):
        with self.assertRaises(RuntimeError):
            uidpool.UidPool().borrow()


class TestErrors(unittest.TestCase):
    def test_setup_error_carries_a_hint(self):
        e = errors.SetupError("not root", hint="use sudo")
        self.assertIn("not root", str(e))
        self.assertIn("use sudo", str(e))

    def test_setup_error_without_hint_has_no_trailing_noise(self):
        self.assertEqual(str(errors.SetupError("plain")), "plain")

    def test_spawn_error_exposes_reason(self):
        e = errors.SpawnError("no_free_uid", "32 in use")
        self.assertEqual(e.reason, "no_free_uid")
        self.assertIn("32 in use", str(e))

    def test_all_inherit_from_the_base(self):
        for cls in (errors.SetupError, errors.SpawnError, errors.ChildGone):
            self.assertTrue(issubclass(cls, errors.UnisolateError))


if __name__ == "__main__":
    unittest.main()
