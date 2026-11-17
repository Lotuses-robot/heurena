"""spawn() and Handle: the public API, end to end.

    sudo python3 -m unittest tests.test_api -v

Everything here goes through the front door. No helper starts a shim, no test
pokes at a cgroup directly unless it is asserting that the API left nothing
behind. If these pass, a consumer can use unisolate; if they fail, nothing
else matters.

Seven statuses, one per way a child can end, because a caller branches on
exactly this and a wrong verdict is worse than a crash.
"""

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import unisolate  # noqa: E402
from unisolate import config, cgroup  # noqa: E402
from unisolate.errors import ChildGone, SpawnError  # noqa: E402
from unisolate.facts import Status  # noqa: E402

PY = ["python3", "-u", "-I", "main.py"]

NORMAL = "print('hi')\n"
NONZERO = "import sys; sys.exit(7)\n"
SLEEPER = "import time; time.sleep(60)\n"
BURNER = "while True: pass\n"
CRASH = "import os; os.kill(os.getpid(), 11)\n"
HOG = "a = bytearray(400*1024*1024)\nfor i in range(0, len(a), 4096): a[i] = 1\n"
SILENT = "import time; time.sleep(60)\n"


def drain(h, limit=1 << 20) -> bytes:
    out = b""
    while len(out) < limit:
        r = h.read()
        if r.data:
            out += r.data
        if r.eof:
            break
    return out


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class ApiTest(unittest.TestCase):
    def setUp(self):
        unisolate.prepare()

    def spawn(self, code, limits=None, **kw):
        return unisolate.spawn({"main.py": code}, kw.pop("command", PY),
                               limits or {"wallMs": 10_000, "memMb": 128}, **kw)


# --- the seven endings -----------------------------------------------------
class TestStatuses(ApiTest):
    def test_ok(self):
        with self.spawn(NORMAL) as h:
            self.assertEqual(drain(h), b"hi\n")
            f = h.wait()
        self.assertIs(f.status, Status.OK)
        self.assertTrue(f.ok)
        self.assertEqual(f.exit_code, 0)
        self.assertIsNone(f.signal)

    def test_nonzero_exit(self):
        with self.spawn(NONZERO) as h:
            f = h.wait()
        self.assertIs(f.status, Status.NONZERO_EXIT)
        self.assertEqual(f.exit_code, 7)
        self.assertFalse(f.ok)

    def test_wall_exceeded(self):
        """The only limit that can stop a child which does nothing."""
        with self.spawn(SLEEPER, {"wallMs": 800, "memMb": 64}) as h:
            started = time.monotonic()
            f = h.wait()
            elapsed = time.monotonic() - started
        self.assertIs(f.status, Status.WALL_EXCEEDED)
        self.assertLess(elapsed, 5, "killed promptly, not at some later sweep")
        self.assertGreaterEqual(f.wall_ms, 800)
        self.assertLess(f.wall_ms, 3000, "and not wildly past the limit")

    def test_cpu_exceeded(self):
        with self.spawn(BURNER, {"wallMs": 30_000, "memMb": 64, "cpuMs": 300}) as h:
            f = h.wait()
        self.assertIs(f.status, Status.CPU_EXCEEDED)
        self.assertGreaterEqual(f.cpu_ms, 300, "the limit must be reached before the kill")
        self.assertLess(f.cpu_ms, 300 + 200, f"overshoot should be small, saw {f.cpu_ms}")

    def test_mem_exceeded(self):
        with self.spawn(HOG, {"wallMs": 30_000, "memMb": 64}) as h:
            f = h.wait()
        self.assertIs(f.status, Status.MEM_EXCEEDED)
        self.assertIsNotNone(f.mem_peak_kb)

    def test_signaled(self):
        with self.spawn(CRASH) as h:
            f = h.wait()
        self.assertIs(f.status, Status.SIGNALED)
        self.assertIsNotNone(f.signal)

    def test_killed_by_caller(self):
        with self.spawn(SLEEPER, {"wallMs": 30_000, "memMb": 64}) as h:
            time.sleep(0.3)
            h.kill()
            f = h.wait()
        self.assertIs(f.status, Status.KILLED)

    def test_a_limit_beats_a_later_natural_exit(self):
        """The first reason recorded wins, and it is never rewritten."""
        with self.spawn(SLEEPER, {"wallMs": 500, "memMb": 64}) as h:
            f = h.wait()
        self.assertIs(f.status, Status.WALL_EXCEEDED)

    def test_caller_kill_after_a_limit_does_not_overwrite_the_verdict(self):
        with self.spawn(SLEEPER, {"wallMs": 500, "memMb": 64}) as h:
            f = h.wait()
            h.kill()          # too late; the verdict is already in
        self.assertIs(f.status, Status.WALL_EXCEEDED)


# --- talking ---------------------------------------------------------------
class TestInteraction(ApiTest):
    def test_request_response(self):
        code = "import sys\nfor line in sys.stdin:\n    print(line.strip()[::-1], flush=True)\n"
        with self.spawn(code, {"wallMs": 10_000, "memMb": 64}) as h:
            for word in ("hello", "world", "abc"):
                h.write((word + "\n").encode())
                self.assertEqual(h.read().data.strip(), word[::-1].encode())
            h.close_stdin()
            f = h.wait()
        self.assertIs(f.status, Status.OK)

    def test_write_after_the_child_is_gone(self):
        """A dead pipe is ChildGone, not a hang and not a bare OSError."""
        with self.spawn("print('bye')\n", {"wallMs": 10_000, "memMb": 64}) as h:
            drain(h)
            h.wait()
            with self.assertRaises(ChildGone):
                h.write(b"anyone there?\n")

    def test_read_returns_eof_when_the_child_ends(self):
        with self.spawn("print('last')\n", {"wallMs": 10_000, "memMb": 64}) as h:
            out = drain(h)
            h.wait()
            r = h.read()
        self.assertEqual(out, b"last\n")
        self.assertTrue(r.eof)
        self.assertEqual(r.data, b"")

    def test_a_child_that_never_writes_does_not_block_read_forever(self):
        """The guarantee the no-timeout design rests on.

        read() blocks. The child sleeps and never writes. The wall clock ends
        the child, its stdout closes, and the read returns eof -- with no
        timeout parameter anywhere.
        """
        with self.spawn(SILENT, {"wallMs": 700, "memMb": 64}) as h:
            started = time.monotonic()
            r = h.read()
            elapsed = time.monotonic() - started
            f = h.wait()
        self.assertTrue(r.eof)
        self.assertIs(f.status, Status.WALL_EXCEEDED)
        self.assertLess(elapsed, 5.0, f"read took {elapsed:.1f}s")

    def test_fileno_supports_a_caller_side_deadline(self):
        """What a Judge uses for 'this player is thinking too long'."""
        import select
        code = "import time\ntime.sleep(0.2)\nprint('late', flush=True)\n"
        with self.spawn(code, {"wallMs": 10_000, "memMb": 64}) as h:
            ready, _, _ = select.select([h.fileno()], [], [], 0.05)
            self.assertEqual(ready, [], "nothing yet: the caller decides this is too slow")
            ready, _, _ = select.select([h.fileno()], [], [], 5.0)
            self.assertEqual(ready, [h.fileno()])
            self.assertEqual(h.read().data.strip(), b"late")
            h.wait()

    def test_stderr_is_captured_and_does_not_block_the_child(self):
        """An unread stderr pipe would eventually stop the child."""
        code = (
            "import sys\n"
            "for i in range(200):\n"
            "    sys.stderr.write('x' * 200 + '\\n')\n"
            "sys.stderr.flush()\n"
            "print('done', flush=True)\n"
        )
        with self.spawn(code, {"wallMs": 15_000, "memMb": 64}) as h:
            self.assertEqual(drain(h), b"done\n")
            f = h.wait()
        self.assertIs(f.status, Status.OK)
        self.assertGreater(len(f.stderr_tail), 0)
        self.assertLessEqual(len(f.stderr_tail), config.STDERR_TAIL_BYTES)

    def test_stdout_flood_is_bounded_by_backpressure_not_by_death(self):
        code = (
            "import sys\n"
            "for i in range(5000):\n"
            "    sys.stdout.write('y' * 100 + '\\n')\n"
            "sys.stdout.flush()\n"
        )
        with self.spawn(code, {"wallMs": 20_000, "memMb": 64}) as h:
            time.sleep(0.3)
            self.assertIsNone(h.poll(), "a blocked writer is still alive")
            out = drain(h)
            f = h.wait()
        self.assertIs(f.status, Status.OK)
        self.assertEqual(len(out), 5000 * 101)


# --- limits are validated before anything is created ----------------------
class TestLimitValidation(ApiTest):
    def test_wall_ms_is_required(self):
        with self.assertRaises(ValueError) as ctx:
            self.spawn(NORMAL, {"memMb": 64})
        self.assertIn("wallMs", str(ctx.exception))

    def test_mem_mb_is_required(self):
        with self.assertRaises(ValueError) as ctx:
            self.spawn(NORMAL, {"wallMs": 1000})
        self.assertIn("memMb", str(ctx.exception))

    def test_cpu_ms_is_optional(self):
        with self.spawn(NORMAL, {"wallMs": 5000, "memMb": 64}) as h:
            self.assertIs(h.wait().status, Status.OK)

    def test_proc_limit_is_optional(self):
        with self.spawn(NORMAL, {"wallMs": 5000, "memMb": 64, "procLimit": 8}) as h:
            self.assertIs(h.wait().status, Status.OK)

    def test_a_bad_value_is_rejected(self):
        for bad in ({"wallMs": 0, "memMb": 64},
                    {"wallMs": 1000, "memMb": -1},
                    {"wallMs": "soon", "memMb": 64}):
            with self.subTest(limits=bad):
                with self.assertRaises(ValueError):
                    self.spawn(NORMAL, bad)

    def test_rejection_costs_nothing(self):
        """A rejected spawn must not have borrowed a uid or made a cgroup."""
        before = unisolate.pool.available
        with self.assertRaises(ValueError):
            self.spawn(NORMAL, {"memMb": 64})
        self.assertEqual(unisolate.pool.available, before)


# --- bad input to spawn ----------------------------------------------------
class TestBadInput(ApiTest):
    def test_files_must_be_str_to_str(self):
        with self.assertRaises(ValueError):
            unisolate.spawn({"main.py": 123}, PY, {"wallMs": 1000, "memMb": 64})

    def test_command_must_be_a_non_empty_list(self):
        for bad in ([], "python3", None):
            with self.subTest(command=bad):
                with self.assertRaises(ValueError):
                    unisolate.spawn({"main.py": NORMAL}, bad, {"wallMs": 1000, "memMb": 64})

    def test_a_setup_failure_raises_spawn_error(self):
        """The six steps failing is reported, not returned as a status."""
        with self.assertRaises(SpawnError) as ctx:
            self.spawn(NORMAL, command=["/work/main.py"])
        self.assertEqual(ctx.exception.reason, "setup_failed")
        self.assertIn("resolve-command", str(ctx.exception))


# --- lifecycle -------------------------------------------------------------
class TestLifecycle(ApiTest):
    def test_close_is_idempotent(self):
        h = self.spawn(NORMAL)
        h.wait()
        h.close()
        h.close()

    def test_with_block_closes(self):
        with self.spawn(NORMAL) as h:
            h.wait()
        self.assertTrue(h._closed)

    def test_leaving_the_block_without_waiting_still_cleans_up(self):
        with self.spawn(SLEEPER, {"wallMs": 30_000, "memMb": 64}) as h:
            time.sleep(0.2)
        self.assertTrue(h._closed)
        # poll() is None after close by contract, so the child being gone has
        # to be established some other way: no process in its cgroup, and no
        # leftover leaf directory.
        self.assertFalse(os.path.isdir(h._leaf), "the leaf must be removed")
        self.assertIsNone(h.poll(), "a closed Handle reports nothing")

    def test_poll_is_none_while_running_and_facts_after(self):
        with self.spawn("import time; time.sleep(0.4)\n",
                        {"wallMs": 10_000, "memMb": 64}) as h:
            self.assertIsNone(h.poll())
            f = h.wait()
        self.assertIsNotNone(f)
        self.assertIs(f.status, Status.OK)

    def test_wait_blocks_past_the_reap_timeout(self):
        """wait() must wait for the child, not for five seconds.

        Regression: Handle.wait() used the supervisor's REAP_TIMEOUT_S (5 s,
        the teardown budget) as its own deadline and raised RuntimeError when
        a child outlived it. Every test child died quickly, so the line was
        never crossed -- while any real caller running a child longer than
        five seconds got a RuntimeError from the most natural call in the API.
        A Player thinking for six seconds is entirely normal.
        """
        with self.spawn("import time; time.sleep(7)\n",
                        {"wallMs": 15_000, "memMb": 64}) as h:
            started = time.monotonic()
            facts = h.wait()          # must not raise
            elapsed = time.monotonic() - started
        self.assertIs(facts.status, Status.OK)
        self.assertGreater(elapsed, 6.5, f"returned after {elapsed:.1f}s")
        self.assertLess(elapsed, 12.0, f"took {elapsed:.1f}s")

    def test_nothing_is_left_behind(self):
        """No leaf and no borrowed slot survive a finished spawn.

        The host-<token> subtree is expected to persist: one watchdog guards
        it for the life of the process, so it is infrastructure, not a leak.
        A child-* inside it would be the leak.
        """
        before = unisolate.pool.available
        with self.spawn(NORMAL) as h:
            drain(h)
            h.wait()
        self.assertEqual(unisolate.pool.available, before, "uid must come back")

        leftovers = []
        for root, dirs, _ in os.walk(config.CGROUP_ROOT):
            leftovers += [os.path.join(root, d) for d in dirs
                          if d.startswith(cgroup.LEAF_PREFIX)]
        self.assertEqual(leftovers, [], "no child cgroup may survive")

    def test_ten_spawns_in_a_row_leak_nothing(self):
        """The leak this would catch: one cgroup per spawn, forever."""
        before = unisolate.pool.available
        for _ in range(10):
            with self.spawn(NORMAL) as h:
                drain(h)
                h.wait()
        self.assertEqual(unisolate.pool.available, before)

    def test_each_spawn_gets_its_own_uid(self):
        a = self.spawn("import os; print(os.getuid())\n", {"wallMs": 5000, "memMb": 64})
        b = self.spawn("import os; print(os.getuid())\n", {"wallMs": 5000, "memMb": 64})
        try:
            self.assertNotEqual(drain(a), drain(b))
            a.wait(); b.wait()
        finally:
            a.close(); b.close()


# --- the caller's own tree -------------------------------------------------
class TestCgroupParent(ApiTest):
    def test_spawning_under_a_caller_owned_group(self):
        parent = cgroup.create_group(os.path.join(config.CGROUP_ROOT, "api-test-eval"))
        try:
            with self.spawn(NORMAL, cgroup_parent=parent) as h:
                self.assertEqual(drain(h), b"hi\n")
                h.wait()
            leaves = [n for n in os.listdir(parent) if n.startswith(cgroup.LEAF_PREFIX)]
            self.assertEqual(leaves, [], "the leaf must be gone")
        finally:
            cgroup.remove_tree(parent)

    def test_a_budget_on_the_parent_lands_on_the_child(self):
        """The budget is the caller's, but it is inherited from above."""
        parent = cgroup.create_group(os.path.join(config.CGROUP_ROOT, "api-test-budget"))
        with open(os.path.join(parent, "memory.max"), "w") as f:
            f.write("64M")
        try:
            with self.spawn(HOG, {"wallMs": 30_000, "memMb": 1024},
                            cgroup_parent=parent) as h:
                f = h.wait()
            self.assertIs(f.status, Status.MEM_EXCEEDED,
                          "the child's own 1 GiB limit is not what binds; "
                          "the parent's 64 MiB is")
        finally:
            cgroup.kill(parent)
            cgroup.remove_tree(parent)


if __name__ == "__main__":
    unittest.main()