"""S6 and S8: the corners of limits and I/O that the main tests skip.

    sudo python3 -m unittest tests.test_edges -v

S6 is about the supervisor: what happens when two limits fire at once, how
precise the CPU overshoot is, and what a very small limit does. S8 is about
pipes: binary data, partial reads, a child that closes its own stdout.

Each case here was probed by hand first; this file is the record of what the
behaviour actually is, so a future change that alters it has to argue with a
test rather than with memory.
"""

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import unisolate  # noqa: E402
from unisolate import config, cgroup  # noqa: E402
from unisolate.facts import Status  # noqa: E402

PY = ["python3", "-u", "-I", "m.py"]
BURN = "while True: pass\n"
SLEEP = "import time; time.sleep(30)\n"


def spawn(code, limits, **kw):
    return unisolate.spawn({"m.py": code}, kw.pop("command", PY),
                           limits, **kw)


def drain(h, cap=1 << 20) -> bytes:
    out = b""
    while len(out) < cap:
        r = h.read()
        if r.data:
            out += r.data
        if r.eof:
            break
    return out


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestCompetingLimits(unittest.TestCase):
    """Which limit gets the blame when two would both fire.

    The rule is "first reason recorded wins", and it is what makes the status
    mean one thing. A caller branching on cpu_exceeded must not occasionally
    get a wall_exceeded for the same child.
    """

    def setUp(self):
        unisolate.prepare()

    def test_cpu_wins_when_it_is_reached_first(self):
        with spawn(BURN, {"wallMs": 30_000, "memMb": 64, "cpuMs": 300}) as h:
            f = h.wait()
        self.assertIs(f.status, Status.CPU_EXCEEDED)
        self.assertLess(f.wall_ms, 30_000, "the wall clock was never the binding limit")

    def test_wall_wins_when_it_is_reached_first(self):
        with spawn(SLEEP, {"wallMs": 400, "memMb": 64, "cpuMs": 30_000}) as h:
            f = h.wait()
        self.assertIs(f.status, Status.WALL_EXCEEDED)
        self.assertLess(f.cpu_ms, 100, "a sleeping child never approaches a CPU limit")

    def test_memory_wins_when_it_is_reached_first(self):
        """The kernel kills before either clock fires."""
        with spawn("a = bytearray(400*1024*1024)\n",
                   {"wallMs": 30_000, "memMb": 64, "cpuMs": 30_000}) as h:
            f = h.wait()
        self.assertIs(f.status, Status.MEM_EXCEEDED)
        self.assertGreater(f.wall_ms, 0)

    def test_two_tight_limits_still_yield_exactly_one_status(self):
        """Both would fire within a few ms of each other; the answer is single."""
        with spawn(BURN, {"wallMs": 300, "memMb": 64, "cpuMs": 280}) as h:
            f = h.wait()
        self.assertIn(f.status, (Status.CPU_EXCEEDED, Status.WALL_EXCEEDED))
        self.assertIsInstance(f.status, Status)


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestCpuOvershoot(unittest.TestCase):
    """How far past the limit the kill lands.

    Measured before, in the design phase, at 8-13 ms with a 10 ms poll. This
    is the same measurement through the public API, because the number a
    caller plans around should come from the thing they will use.
    """

    def setUp(self):
        unisolate.prepare()

    def test_overshoot_is_bounded_and_does_not_scale_with_the_limit(self):
        seen = {}
        for limit in (200, 1000):
            over = []
            for _ in range(3):
                with spawn(BURN, {"wallMs": 30_000, "memMb": 64, "cpuMs": limit}) as h:
                    f = h.wait()
                over.append(f.cpu_ms - limit)
            seen[limit] = over

        for limit, over in seen.items():
            self.assertGreaterEqual(min(over), 0,
                                    f"cpu_ms below the limit at {limit}: {over}")
            self.assertLess(max(over), 80,
                            f"overshoot at {limit} ms was {over}; the poll interval "
                            f"is {config.POLL_INTERVAL_MS} ms")

        # A 5x larger limit must not mean a 5x larger overshoot: overshoot is
        # governed by the poll interval, not by the budget.
        self.assertLess(max(seen[1000]) - max(seen[200]), 60,
                        f"overshoot scaled with the limit: {seen}")

    def test_the_reported_cpu_is_above_the_limit_never_clamped(self):
        """facts() reports the observation, not the promise."""
        limit = 150
        with spawn(BURN, {"wallMs": 30_000, "memMb": 64, "cpuMs": limit}) as h:
            f = h.wait()
        self.assertGreaterEqual(f.cpu_ms, limit)


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestTinyLimits(unittest.TestCase):
    def setUp(self):
        unisolate.prepare()

    def test_a_one_millisecond_wall_limit_sill_ends_the_child(self):
        """Import time alone exceeds it; the point is that nothing hangs."""
        with spawn(SLEEP, {"wallMs": 1, "memMb": 64}) as h:
            f = h.wait()
        self.assertIs(f.status, Status.WALL_EXCEEDED)
        self.assertLess(f.wall_ms, 5000)

    def test_a_one_millisecond_cpu_limit_ends_a_burner(self):
        with spawn(BURN, {"wallMs": 30_000, "memMb": 64, "cpuMs": 1}) as h:
            f = h.wait()
        self.assertIs(f.status, Status.CPU_EXCEEDED)


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestPipeEdges(unittest.TestCase):
    """S8: binary, partial, and self-closed streams."""

    def setUp(self):
        unisolate.prepare()

    def test_binary_round_trip(self):
        """Bytes are bytes: no encoding, no newline handling, no EOF marker."""
        payload = bytes(range(256)) * 8
        with spawn("import sys\nd = sys.stdin.buffer.read()\nsys.stdout.buffer.write(d)\n",
                   {"wallMs": 5000, "memMb": 64}) as h:
            h.write(payload)
            h.close_stdin()
            got = drain(h)
            h.wait()
        self.assertEqual(got, payload)

    def test_max_bytes_limits_one_read_not_the_stream(self):
        with spawn("import sys\nsys.stdout.write('x' * 1000)\n",
                   {"wallMs": 5000, "memMb": 64}) as h:
            first = h.read(max_bytes=10)
            self.assertLessEqual(len(first.data), 10)
            rest = drain(h)
            h.wait()
        self.assertGreater(len(rest), 900, "the rest of the stream is still there")

    def test_a_child_that_closes_its_own_stdout_produces_eof(self):
        with spawn("import os\nos.close(1)\n",
                   {"wallMs": 5000, "memMb": 64}) as h:
            r = h.read()
            f = h.wait()
        self.assertTrue(r.eof)
        self.assertIs(f.status, Status.OK)

    def test_a_child_that_never_reads_stdin_blocks_write_not_forever(self):
        """write() blocks when the pipe fills; the wall clock ends the child."""
        code = "import time\ntime.sleep(30)\n"
        with spawn(code, {"wallMs": 700, "memMb": 64}) as h:
            started = time.monotonic()
            try:
                for _ in range(200):
                    h.write(b"z" * 4096)
            except Exception:
                pass
            f = h.wait()
            elapsed = time.monotonic() - started
        self.assertIs(f.status, Status.WALL_EXCEEDED)
        self.assertLess(elapsed, 10, f"write blocked for {elapsed:.1f}s past the limit")

    def test_empty_write_is_harmless(self):
        with spawn("print('ok')\n", {"wallMs": 5000, "memMb": 64}) as h:
            h.write(b"")
            self.assertEqual(drain(h), b"ok\n")
            h.wait()

    def test_a_large_single_write_arrives_complete(self):
        n = 100_000
        with spawn("import sys\nd = sys.stdin.buffer.read()\nprint(len(d), flush=True)\n",
                   {"wallMs": 10_000, "memMb": 64}) as h:
            h.write(b"a" * n)
            h.close_stdin()
            self.assertEqual(drain(h).strip(), str(n).encode())
            h.wait()


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestStderr(TestPipeEdges):
    """Two readers of the same stream, with different lifetimes.

    stderr_stream() is for forwarding as it happens; Facts.stderr_tail is for
    the post-mortem. Draining the first must not empty the second -- a caller
    that forwards diagnostics would otherwise destroy the only record of why
    a child died.
    """

    def test_stream_delivers_as_it_arrives(self):
        code = (
            "import sys, time\n"
            "for i in range(3):\n"
            "    sys.stderr.write(f'line {i}\\n'); sys.stderr.flush()\n"
            "    time.sleep(0.15)\n"
            "print('done', flush=True)\n"
        )
        with spawn(code, {"wallMs": 10_000, "memMb": 64}) as h:
            seen = []
            for _ in range(12):
                chunk = h.stderr_stream()
                if chunk:
                    seen.append(chunk.decode().strip())
                if h.poll():
                    break
                time.sleep(0.1)
            tail = h.stderr_stream()
            if tail:
                seen.append(tail.decode().strip())
            self.assertEqual(drain(h), b"done\n")
            f = h.wait()

        joined = "\n".join(seen)
        for i in range(3):
            self.assertIn(f"line {i}", joined)
        self.assertIn("line 0", f.stderr_tail.decode())

    def test_draining_the_stream_does_not_empty_the_tail(self):
        with spawn("import sys\nsys.stderr.write('important\\n')\n",
                   {"wallMs": 5000, "memMb": 64}) as h:
            h.wait()
            first = h.stderr_stream()
            self.assertIn(b"important", first)
            f_status = h.poll() or h.wait()
        self.assertIn(b"important", f_status.stderr_tail,
                      "the tail must survive a drain")

    def test_stream_is_empty_when_nothing_was_written(self):
        with spawn("print('quiet')\n", {"wallMs": 5000, "memMb": 64}) as h:
            drain(h)
            h.wait()
            self.assertEqual(h.stderr_stream(), b"")
            self.assertEqual(h.stderr_stream(), b"", "idempotent when empty")

    def test_the_stream_is_bounded(self):
        """A caller that never drains must not turn stderr into unbounded memory."""
        code = (
            "import sys\n"
            "for _ in range(2000):\n"
            "    sys.stderr.write('z' * 200 + '\\n')\n"
            "sys.stderr.flush()\n"
        )
        with spawn(code, {"wallMs": 15_000, "memMb": 64}) as h:
            h.wait()
            buffered = h.stderr_stream()
        self.assertLessEqual(len(buffered), config.STDERR_TAIL_BYTES)
        self.assertGreater(len(buffered), 0)

    def test_stderr_never_blocks_the_child(self):
        """The reader must keep draining even if nobody calls stderr_stream."""
        code = (
            "import sys\n"
            "for _ in range(1000):\n"
            "    sys.stderr.write('q' * 200 + '\\n')\n"
            "print('survived', flush=True)\n"
        )
        with spawn(code, {"wallMs": 15_000, "memMb": 64}) as h:
            self.assertEqual(drain(h).strip(), b"survived")
            self.assertIs(h.wait().status, Status.OK)


if __name__ == "__main__":
    unittest.main()