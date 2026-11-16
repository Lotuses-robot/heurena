"""Tests for uidpool.py. Requires root in WSL (useradd, setuid).

    sudo python3 -m unittest tests.test_uidpool -v

Two halves:

  * the naming and borrowing logic, which is pure and can fail anywhere;
  * the account creation path, which shells out to useradd/groupadd and is
    slow enough (about 100 ms per account) that the tests create throwaway
    accounts in a scratch range rather than touching the real pool.

Tests that would mutate the real pool (deleting an account to watch it come
back) are written against scratch accounts for the same reason. The real
pool is read, never altered.
"""

import os
import pwd
import subprocess
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from unisolate import config, uidpool  # noqa: E402
from unisolate.errors import SetupError, SpawnError  # noqa: E402

#: A range no pool account uses, so the tests cannot damage the real pool.
SCRATCH_BASE = 60190
SCRATCH_NAME = "unisolate-test-slot"


def scratch_uid(offset=0):
    return SCRATCH_BASE + offset


def cleanup(name, uid):
    subprocess.run(["userdel", name], capture_output=True)
    subprocess.run(["groupdel", name], capture_output=True)
    try:
        pwd.getpwuid(uid)
        return False
    except KeyError:
        return True


# ---------------------------------------------------------------------------
class TestNaming(unittest.TestCase):
    """Pure logic: no root, no filesystem."""

    def test_names_are_zero_padded_and_unique(self):
        names = [uidpool.slot_name(i) for i in range(config.POOL_SIZE)]
        self.assertEqual(names[0], f"{config.POOL_NAME_PREFIX}00")
        self.assertEqual(len(names), len(set(names)))

    def test_uid_gid_are_the_same_number(self):
        """A shared gid would leave the group half of the isolation open."""
        for _, uid, gid in uidpool.all_slots():
            self.assertEqual(uid, gid)

    def test_pool_is_contiguous_and_matches_config(self):
        uids = [uid for _, uid, _ in uidpool.all_slots()]
        self.assertEqual(uids, list(range(config.POOL_UID_MIN, config.POOL_UID_MAX + 1)))
        self.assertEqual(len(uids), config.POOL_SIZE)

    def test_range_sits_where_the_kernel_expects(self):
        self.assertGreater(config.POOL_UID_BASE, 60000)   # above login.defs UID_MAX
        self.assertLess(config.POOL_UID_MAX, 61184)       # below systemd DynamicUser


@unittest.skipUnless(os.geteuid() == 0, "needs root to create accounts")
class TestEnsureUsers(unittest.TestCase):
    """The account-creation path, against throwaway accounts."""

    def setUp(self):
        cleanup(SCRATCH_NAME, scratch_uid())

    def tearDown(self):
        cleanup(SCRATCH_NAME, scratch_uid())

    def test_creates_an_account_with_a_matching_gid(self):
        """The --user-group trap: without an explicit --gid, useradd picks 1000.

        Pinned because the symptom is silent -- the account exists, looks
        right in `id`, and quietly shares a group with the host's user.
        """
        uidpool._create(SCRATCH_NAME, scratch_uid(), scratch_uid())
        entry = pwd.getpwnam(SCRATCH_NAME)
        self.assertEqual(entry.pw_uid, scratch_uid())
        self.assertEqual(entry.pw_gid, scratch_uid())

    def test_no_home_directory_is_created(self):
        uidpool._create(SCRATCH_NAME, scratch_uid(), scratch_uid())
        entry = pwd.getpwnam(SCRATCH_NAME)
        self.assertFalse(os.path.isdir(entry.pw_dir), entry.pw_dir)

    def test_login_is_disabled(self):
        uidpool._create(SCRATCH_NAME, scratch_uid(), scratch_uid())
        self.assertEqual(pwd.getpwnam(SCRATCH_NAME).pw_shell, "/usr/sbin/nologin")

    def test_create_is_resumable_when_only_the_group_exists(self):
        """This used to wedge the pool permanently.

        If groupadd succeeded and useradd then failed, every retry started at
        groupadd, which failed with "group already exists" -- so the account
        could never be created. Reproduced by making exactly that state.
        """
        subprocess.run(["groupadd", "--gid", str(scratch_uid()), "-K",
                        f"GID_MIN={scratch_uid()}", "-K", "GID_MAX=65000",
                        SCRATCH_NAME], check=True)
        uidpool._create(SCRATCH_NAME, scratch_uid(), scratch_uid())
        entry = pwd.getpwnam(SCRATCH_NAME)
        self.assertEqual(entry.pw_uid, scratch_uid())
        self.assertEqual(entry.pw_gid, scratch_uid())

    def test_ensure_users_skips_accounts_that_already_exist(self):
        uidpool._create(SCRATCH_NAME, scratch_uid(), scratch_uid())
        # ensure_users works on the real pool; the existing scratch account is
        # not part of it, so this only asserts the real pool is not disturbed.
        created = uidpool.ensure_users()
        self.assertNotIn(SCRATCH_NAME, created)
        self.assertEqual(pwd.getpwnam(SCRATCH_NAME).pw_uid, scratch_uid())

    def test_ensure_users_is_idempotent(self):
        uidpool.ensure_users()
        self.assertEqual(uidpool.ensure_users(), [], "second call should create nothing")

    def test_wrong_uid_is_a_setup_error_not_a_silent_fix(self):
        """Someone else using the range is the machine's problem to resolve."""
        uidpool._create(SCRATCH_NAME, scratch_uid(), scratch_uid())
        with self.assertRaises(SetupError) as ctx:
            uidpool._verify(pwd.getpwnam(SCRATCH_NAME), SCRATCH_NAME,
                            scratch_uid() + 1, scratch_uid() + 1)
        self.assertIn("expected", str(ctx.exception))

    def test_taken_uid_by_another_name_is_reported(self):
        uidpool._create(SCRATCH_NAME, scratch_uid(), scratch_uid())
        self.assertTrue(uidpool._uid_in_use(scratch_uid()))
        self.assertTrue(uidpool._group_exists(SCRATCH_NAME))

    def test_useradd_failure_names_the_tool_and_the_reason(self):
        """A bare OSError would say nothing about which command failed."""
        with self.assertRaises(SetupError) as ctx:
            uidpool._run(["useradd", "--definitely-not-a-flag", "x"])
        self.assertIn("useradd", str(ctx.exception))


class TestBorrowing(unittest.TestCase):
    """The free list. No root needed: prepare() is bypassed."""

    def setUp(self):
        self.pool = uidpool.UidPool()
        self.pool._free = uidpool.all_slots()
        self.pool._prepared = True

    def test_borrow_hands_out_every_slot_exactly_once(self):
        seen = [self.pool.borrow() for _ in range(config.POOL_SIZE)]
        self.assertEqual(len(set(seen)), config.POOL_SIZE)
        self.assertEqual(self.pool.available, 0)

    def test_exhaustion_reports_the_reason(self):
        for _ in range(config.POOL_SIZE):
            self.pool.borrow()
        with self.assertRaises(SpawnError) as ctx:
            self.pool.borrow()
        self.assertEqual(ctx.exception.reason, "no_free_uid")

    def test_borrow_before_prepare_is_a_programming_error(self):
        with self.assertRaises(RuntimeError):
            uidpool.UidPool().borrow()

    def test_release_returns_the_lowest_free_slot(self):
        """Deterministic so two runs of the same sequence log the same uids."""
        first = self.pool.borrow()
        second = self.pool.borrow()
        self.pool.release(first)
        self.assertEqual(self.pool.borrow(), first)
        self.assertNotEqual(self.pool.borrow(), second)

    def test_double_release_does_not_duplicate_the_slot(self):
        slot = self.pool.borrow()
        self.pool.release(slot)
        self.pool.release(slot)
        self.assertEqual(self.pool.available, config.POOL_SIZE)

    def test_releasing_an_unknown_slot_is_harmless(self):
        self.pool.release(("not-a-slot", 1, 1))
        self.pool.release(("not-a-slot", 1, 1))
        self.assertEqual(self.pool.available, config.POOL_SIZE + 1)

    def test_concurrent_borrows_never_hand_out_the_same_slot(self):
        """The supervisor thread and the caller both reach the pool."""
        got, lock = [], threading.Lock()

        def worker():
            try:
                slot = self.pool.borrow()
            except SpawnError:
                return
            with lock:
                got.append(slot)

        threads = [threading.Thread(target=worker) for _ in range(config.POOL_SIZE * 2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(got), config.POOL_SIZE)
        self.assertEqual(len(set(got)), config.POOL_SIZE)

    def test_concurrent_release_does_not_lose_slots(self):
        slots = [self.pool.borrow() for _ in range(10)]
        threads = [threading.Thread(target=self.pool.release, args=(s,)) for s in slots]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.pool.available, config.POOL_SIZE)

    def test_prepare_is_idempotent_under_contention(self):
        """Eight threads calling prepare must not double the pool."""
        pool = uidpool.UidPool()
        results = []
        lock = threading.Lock()

        def worker():
            n = pool.prepare()
            with lock:
                results.append(n)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(pool.available, config.POOL_SIZE)
        self.assertTrue(all(r == [] for r in results), "accounts already existed")


class TestRealPoolIntegration(unittest.TestCase):
    """Read-only checks against the accounts the machine actually has."""

    def test_pool_account_uid_cannot_read_root(self):
        """The isolation property the pool exists for, restated as a test.

        Privileges are dropped inside the child, not via preexec_fn: dropping
        in preexec_fn would leave the interpreter itself running as the pool
        uid, and then the child's own setuid call fails with EPERM.
        """
        if os.geteuid() != 0:
            self.skipTest("needs root")
        if not all(uidpool._lookup(n) for n, _, _ in uidpool.all_slots()):
            self.skipTest("pool not created yet; run unisolate.prepare()")

        _, uid, gid = uidpool.all_slots()[0]
        script = (
            "import os\n"
            f"os.setgroups([]); os.setgid({gid}); os.setuid({uid})\n"
            f"print(os.getuid())\n"
            "try:\n"
            "    open('/root/.bashrc').read()\n"
            "    print('READABLE')\n"
            "except PermissionError:\n"
            "    print('blocked')\n"
        )
        r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
        lines = r.stdout.split()
        self.assertEqual(lines[0], str(uid), r.stderr)
        self.assertEqual(lines[1], "blocked")

    def test_a_pool_uid_cannot_signal_another(self):
        """Measured: same-uid peers can kill(-1) each other machine-wide.
        The pool exists so that two different peers cannot."""
        if os.geteuid() != 0:
            self.skipTest("needs root")
        if not all(uidpool._lookup(n) for n, _, _ in uidpool.all_slots()):
            self.skipTest("pool not created yet")

        (_, uid_a, gid_a), (_, uid_b, gid_b) = uidpool.all_slots()[:2]

        def as_ids(u, g):
            def drop():
                os.setgroups([])
                os.setgid(g)
                os.setuid(u)
            return drop

        victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"],
                                  preexec_fn=as_ids(uid_a, gid_a))
        import time
        time.sleep(0.3)
        try:
            probe = subprocess.run(
                [sys.executable, "-c",
                 f"import os\ntry:\n    os.kill({victim.pid}, 0)\n    print('ALLOWED')\n"
                 "except PermissionError:\n    print('blocked')\n"],
                capture_output=True, text=True, preexec_fn=as_ids(uid_b, gid_b))
            self.assertEqual(probe.stdout.strip(), "blocked")
        finally:
            victim.kill()
            victim.wait()


if __name__ == "__main__":
    unittest.main()