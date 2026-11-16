"""Tests for cgroup.py against the real kernel. Requires root in WSL.

    sudo python3 -m unittest tests.test_cgroup -v

Nothing here is mocked. The behaviours being checked -- controller
inheritance, no-internal-process, recursive kill, accounting -- are properties
of the kernel, and a mock would only assert that we believe what we wrote.

Every test creates its own leaf under a private parent and removes it, so the
file can be run repeatedly and alongside other work.
"""

import os
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from unisolate import config, cgroup  # noqa: E402
from unisolate.errors import SetupError, SpawnError  # noqa: E402

UID = GID = 60001


def as_uid(uid=UID, gid=GID):
    def drop():
        os.setgroups([])
        os.setgid(gid)
        os.setuid(uid)
    return drop


#: A child that waits for permission before doing anything.
#:
#: Why not have the child write its own cgroup.procs? Because after setuid it
#: cannot -- cgroupfs files are root-owned, and that is precisely why the shim
#: joins the cgroup BEFORE dropping privileges (架构设计.md §3.2, step 5 then 6).
#: So the parent joins it, and this handshake removes the race: without it the
#: child can finish, or allocate its memory, before the parent's write lands,
#: and then the test measures nothing.
#:
#: argv: [0]='-c' [1]=ready_fd -- the child blocks reading it until the parent
#: closes the write end, having already placed the child in the cgroup.
GATE = "import os, sys\nos.read(int(sys.argv[1]), 1)\n"


def gated(code, ready_fd):
    """A subprocess that blocks until the parent closes `ready_fd`, then runs `code`."""
    return [sys.executable, "-c", GATE + code, str(ready_fd)]


def start_gated(code, leaf):
    """Start a child and place it in `leaf` before letting it run.

    Returns (Popen, leaf). The child is guaranteed to be a member of the
    cgroup for its entire working life, which is what the accounting and
    limit tests need.
    """
    ready_r, ready_w = os.pipe()
    p = subprocess.Popen(gated(code, ready_r), preexec_fn=as_uid(),
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         pass_fds=(ready_r,), close_fds=True)
    os.close(ready_r)

    with open(os.path.join(leaf, "cgroup.procs"), "w") as f:
        f.write(str(p.pid))
    os.close(ready_w)       # child wakes up here
    return p


@unittest.skipUnless(os.geteuid() == 0, "needs root: cgroupfs and setuid")
class TestEnsureRoot(unittest.TestCase):
    def test_idempotent(self):
        cgroup.ensure_root()
        cgroup.ensure_root()
        self.assertTrue(os.path.isdir(config.CGROUP_ROOT))

    def test_root_gets_controllers_for_its_children(self):
        """Without this, leaves appear but memory.max/pids.max are missing.

        This is the failure that was silent: leaves created fine, spawns
        succeeded, and the limits were simply not there.
        """
        cgroup.ensure_root()
        with open(os.path.join(config.CGROUP_ROOT, "cgroup.subtree_control")) as f:
            enabled = set(f.read().split())
        self.assertEqual(enabled, set(cgroup.CONTROLLERS))

    def test_controllers_come_from_the_parent_too(self):
        cgroup.ensure_root()
        parent = os.path.dirname(config.CGROUP_ROOT)
        with open(os.path.join(parent, "cgroup.subtree_control")) as f:
            self.assertTrue(set(cgroup.CONTROLLERS) <= set(f.read().split()))

    def test_non_root_reports_a_setup_error(self):
        """The message has to say 'root', not leak an EACCES traceback."""
        if os.geteuid() != 0:
            self.skipTest("already unprivileged")
        src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
        script = (
            "import sys\n"
            f"sys.path.insert(0, {src!r})\n"
            "from unisolate import cgroup\n"
            "from unisolate.errors import SetupError\n"
            "try:\n"
            "    cgroup.ensure_root('/sys/fs/cgroup/unisolate-nonroot')\n"
            "except SetupError as e:\n"
            "    print('SETUP_ERROR', e)\n"
        )
        r = subprocess.run([sys.executable, "-c", script], capture_output=True,
                           text=True, preexec_fn=as_uid())
        self.assertIn("SETUP_ERROR", r.stdout, r.stdout + r.stderr)
        self.assertIn("root", r.stdout.lower())


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestLeaf(unittest.TestCase):
    def setUp(self):
        cgroup.ensure_root()
        self.parent = os.path.join(config.CGROUP_ROOT, "test-parent")
        os.makedirs(self.parent, exist_ok=True)
        cgroup._enable_controllers(self.parent)

    def tearDown(self):
        for name in os.listdir(self.parent) if os.path.isdir(self.parent) else []:
            leaf = os.path.join(self.parent, name)
            cgroup.kill(leaf)
            cgroup.remove(leaf)
        cgroup.remove(self.parent)

    def test_leaf_has_the_limit_files(self):
        leaf = cgroup.create_leaf(self.parent, "a")
        for f in ("cpu.stat", "memory.max", "pids.max", "cgroup.kill", "memory.events"):
            self.assertTrue(os.path.exists(os.path.join(leaf, f)), f)
        cgroup.remove(leaf)

    def test_duplicate_name_is_refused(self):
        """Adopting a leftover leaf would give the new child someone else's
        accounting and someone else's limits."""
        leaf = cgroup.create_leaf(self.parent, "dup")
        with self.assertRaises(SpawnError) as ctx:
            cgroup.create_leaf(self.parent, "dup")
        self.assertEqual(ctx.exception.reason, "cgroup_exists")
        cgroup.remove(leaf)

    def test_leaf_can_hold_a_process(self):
        """EBUSY if controllers were mistakenly enabled on the leaf itself."""
        leaf = cgroup.create_leaf(self.parent, "hold")
        p = start_gated("import time; time.sleep(30)", leaf)
        self.assertIn(p.pid, cgroup.procs(leaf))
        cgroup.kill(leaf)
        p.communicate()
        cgroup.remove(leaf)

    def test_enabling_controllers_on_a_leaf_breaks_it(self):
        """Pins the rule down: subtree_control non-empty => cannot hold procs."""
        leaf = cgroup.create_leaf(self.parent, "nosub")
        cgroup._enable_controllers(leaf)   # deliberately wrong
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                             preexec_fn=as_uid())
        with self.assertRaises(OSError):
            with open(os.path.join(leaf, "cgroup.procs"), "w") as f:
                f.write(str(p.pid))
        p.kill()
        p.wait()
        # remove the controllers so the leaf can be cleaned up
        with open(os.path.join(leaf, "cgroup.subtree_control"), "w") as f:
            f.write("-cpu -memory -pids")
        cgroup.remove(leaf)


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestLimits(unittest.TestCase):
    def setUp(self):
        cgroup.ensure_root()
        self.parent = os.path.join(config.CGROUP_ROOT, "test-limits")
        os.makedirs(self.parent, exist_ok=True)
        cgroup._enable_controllers(self.parent)
        self.leaf = cgroup.create_leaf(self.parent, "l")

    def tearDown(self):
        cgroup.kill(self.leaf)
        cgroup.remove(self.leaf)
        cgroup.remove(self.parent)

    def test_memory_max_is_written(self):
        cgroup.apply_limits(self.leaf, mem_mb=64, proc_limit=None)
        self.assertEqual(cgroup._read(os.path.join(self.leaf, "memory.max")), str(64 * 1024 * 1024))

    def test_swap_is_disabled_alongside_memory(self):
        """Otherwise the child swaps instead of being OOM-killed."""
        cgroup.apply_limits(self.leaf, mem_mb=64, proc_limit=None)
        self.assertEqual(cgroup._read(os.path.join(self.leaf, "memory.swap.max")), "0")

    def test_pids_max_is_written(self):
        cgroup.apply_limits(self.leaf, mem_mb=None, proc_limit=8)
        self.assertEqual(cgroup._read(os.path.join(self.leaf, "pids.max")), "8")

    def test_none_means_no_constraint(self):
        cgroup.apply_limits(self.leaf, mem_mb=None, proc_limit=None)
        self.assertEqual(cgroup._read(os.path.join(self.leaf, "memory.max")), "max")
        self.assertEqual(cgroup._read(os.path.join(self.leaf, "pids.max")), "max")

    def test_memory_limit_actually_kills(self):
        """The whole point. 400 MB in a 64 MB cage."""
        cgroup.apply_limits(self.leaf, mem_mb=64, proc_limit=None)
        p = start_gated("a = bytearray(400 * 1024 * 1024)\n"
                        "for i in range(0, len(a), 4096): a[i] = 1\n", self.leaf)
        p.wait(timeout=60)
        self.assertNotEqual(p.returncode, 0)
        self.assertTrue(cgroup.oom_killed(self.leaf), "memory.events should record oom_kill")

    def test_pids_limit_blocks_forks(self):
        cgroup.apply_limits(self.leaf, mem_mb=None, proc_limit=8)
        script = (
            "import subprocess, sys, time\n"
            "made = 0\n"
            "for _ in range(50):\n"
            "    try:\n"
            "        subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'])\n"
            "        made += 1\n"
            "    except OSError:\n"
            "        break\n"
            "print(made)\n"
        )
        p = start_gated(script, self.leaf)
        out, _ = p.communicate(timeout=60)
        made = int((out or b"").decode().strip() or 0)
        self.assertLess(made, 50, f"pids.max=8 should stop it well short of 50, got {made}")


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestUsage(unittest.TestCase):
    def setUp(self):
        cgroup.ensure_root()
        self.parent = os.path.join(config.CGROUP_ROOT, "test-usage")
        os.makedirs(self.parent, exist_ok=True)
        cgroup._enable_controllers(self.parent)
        self.leaf = cgroup.create_leaf(self.parent, "u")

    def tearDown(self):
        cgroup.kill(self.leaf)
        cgroup.remove(self.leaf)
        cgroup.remove(self.parent)

    def _run(self, code):
        p = start_gated(code, self.leaf)
        p.communicate(timeout=60)
        return p

    def test_cpu_usec_rises_with_work(self):
        self._run("pass")
        after_idle = cgroup.read_cpu_usec(self.leaf)
        self.assertIsNotNone(after_idle)

        cgroup.remove(self.leaf)
        self.leaf = cgroup.create_leaf(self.parent, "u2")
        self._run("x = 0\nfor i in range(3_000_000): x += i\n")
        after_work = cgroup.read_cpu_usec(self.leaf)
        self.assertGreater(after_work, after_idle)

    def test_cpu_usec_is_stable_once_the_process_stops(self):
        """No rstat lag to wait out -- measured spread was 0.00 ms over 600 ms."""
        self._run("x = 0\nfor i in range(1_000_000): x += i\n")
        first = cgroup.read_cpu_usec(self.leaf)
        time.sleep(0.3)
        self.assertEqual(cgroup.read_cpu_usec(self.leaf), first)

    def test_memory_peak_reflects_allocation(self):
        self._run("a = bytearray(32 * 1024 * 1024)\n"
                  "for i in range(0, len(a), 4096): a[i] = 1\n")
        self.assertGreater(cgroup.read_mem_peak_kb(self.leaf), 32 * 1024)

    def test_oom_killed_is_false_for_a_clean_exit(self):
        self._run("pass")
        self.assertFalse(cgroup.oom_killed(self.leaf))


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestKill(unittest.TestCase):
    def setUp(self):
        cgroup.ensure_root()
        self.parent = os.path.join(config.CGROUP_ROOT, "test-kill")
        os.makedirs(self.parent, exist_ok=True)
        cgroup._enable_controllers(self.parent)
        self.leaf = cgroup.create_leaf(self.parent, "k")

    def tearDown(self):
        cgroup.kill(self.leaf)
        cgroup.remove(self.leaf)
        cgroup.remove(self.parent)

    def _spawn(self, code):
        return start_gated(code, self.leaf)

    def test_kills_a_plain_child(self):
        p = self._spawn("import time; time.sleep(30)")
        time.sleep(0.3)
        cgroup.kill(self.leaf)
        self.assertEqual(cgroup.procs(self.leaf), [])
        p.wait(timeout=10)

    def test_kills_a_double_forked_setsid_escapee(self):
        """The grandchild orphans itself and starts its own session. It is
        still in the cgroup, which is the whole reason kill is recursive."""
        self._spawn(
            "import os, time\n"
            "if os.fork() == 0:\n"
            "    os.setsid()\n"
            "    time.sleep(60)\n"
            "import sys; sys.exit(0)\n")
        for _ in range(40):
            if cgroup.procs(self.leaf):
                break
            time.sleep(0.05)
        self.assertTrue(cgroup.procs(self.leaf), "the grandchild should still be tracked")
        cgroup.kill(self.leaf)
        self.assertEqual(cgroup.procs(self.leaf), [])

    def test_kill_is_not_synchronous(self):
        """The write returns before the cgroup is empty.

        Pinned because remove() would otherwise fail with EBUSY and leave the
        leaf behind -- which is exactly what happened before kill() learned
        to wait. The observed sequence is: write returns, cgroup.procs still
        populated, empties within tens of milliseconds.
        """
        p = self._spawn("import time; time.sleep(30)")
        time.sleep(0.3)
        self.assertFalse(cgroup.kill(self.leaf, wait=False),
                         "immediately after the write the cgroup should still hold pids")
        self.assertTrue(cgroup.kill(self.leaf, wait=True),
                        "waiting should see it empty")
        p.communicate()

    def test_dead_means_not_in_the_cgroup_not_absent_from_proc(self):
        """A killed process can answer kill(pid, 0) as a zombie.

        Pinning this down matters because `kill(pid, 0)` is the obvious
        liveness check and it is the wrong one.
        """
        p = self._spawn("import time; time.sleep(30)")
        time.sleep(0.3)
        pids = cgroup.procs(self.leaf)
        cgroup.kill(self.leaf)
        time.sleep(0.2)

        self.assertEqual(cgroup.procs(self.leaf), [], "cgroup must be empty")
        for pid in pids:
            try:
                state = open(f"/proc/{pid}/stat").read().split()[2]
            except FileNotFoundError:
                continue
            self.assertIn(state, ("Z", "X"), f"pid {pid} is still {state}, not dead")
        p.wait()


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestSweepOrphans(unittest.TestCase):
    def setUp(self):
        cgroup.ensure_root()
        self.parent = os.path.join(config.CGROUP_ROOT, "test-sweep")
        os.makedirs(self.parent, exist_ok=True)
        cgroup._enable_controllers(self.parent)

    def tearDown(self):
        for name in os.listdir(self.parent) if os.path.isdir(self.parent) else []:
            sub = os.path.join(self.parent, name)
            cgroup.kill(sub)
            cgroup.remove(sub)
        cgroup.remove(self.parent)

    def test_kills_and_removes_leftover_leaves(self):
        leaf = cgroup.create_leaf(self.parent, cgroup.LEAF_PREFIX + "orphan")
        p = start_gated("import time; time.sleep(60)", leaf)
        time.sleep(0.2)

        swept = cgroup.sweep_orphans(self.parent)

        self.assertEqual([os.path.basename(s) for s in swept], [cgroup.LEAF_PREFIX + "orphan"])
        self.assertFalse(os.path.isdir(leaf))
        p.wait(timeout=10)
        self.assertNotEqual(p.returncode, 0, "the orphan must have been killed")

    def test_ignores_directories_that_are_not_ours(self):
        """Someone else's tree may legitimately live under the same parent."""
        foreign = os.path.join(self.parent, "not-a-leaf")
        os.makedirs(foreign, exist_ok=True)
        swept = cgroup.sweep_orphans(self.parent)
        self.assertEqual(swept, [])
        self.assertTrue(os.path.isdir(foreign))

    def test_sweeping_an_absent_root_is_a_no_op(self):
        self.assertEqual(cgroup.sweep_orphans("/sys/fs/cgroup/does-not-exist"), [])


if __name__ == "__main__":
    unittest.main()