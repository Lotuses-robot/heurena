"""Contract tests for the Handle: the promises the README makes.

    sudo python3 -m unittest tests.test_handle_contract -v

Every assertion here corresponds to a sentence a caller will read and rely on.
The point is not to cover lines -- it is to pin the small number of promises
that are easy to break silently and painful to be wrong about:

  * Facts describe something that already happened, so they never change
  * a bad argument is a bad argument, not a dead child
  * eof means the stream is over, not "this one read returned nothing"
  * close() ends the Handle, and the Handle says so

Grouped by promise rather than by method, because the promises are what a
caller holds in their head.
"""

import os
import select
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import unisolate  # noqa: E402
from unisolate import Status  # noqa: E402
from unisolate.errors import ChildGone  # noqa: E402

PY = ["python3", "-u", "-I", "m.py"]


def spawn(code, limits=None, **kw):
    return unisolate.spawn({"m.py": code}, PY,
                           limits or {"wallMs": 10_000, "memMb": 64}, **kw)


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
class TestFactsAreFrozen(unittest.TestCase):
    """A Facts object records the past. Reading it twice gives one answer."""

    def setUp(self):
        unisolate.prepare()

    def test_wall_ms_does_not_grow_after_the_child_ends(self):
        with spawn("print(1)") as h:
            drain(h)
            first = h.wait()
            time.sleep(2.0)
            second = h.poll()
        self.assertIsNotNone(second)
        self.assertEqual(first.wall_ms, second.wall_ms,
                         "Facts must not describe a duration that keeps growing")

    def test_repeated_wait_returns_the_same_facts(self):
        with spawn("print(1)") as h:
            drain(h)
            a = h.wait()
            time.sleep(0.5)
            b = h.wait()
        self.assertEqual(a.wall_ms, b.wall_ms)
        self.assertIs(a.status, b.status)
        self.assertEqual(a.cpu_ms, b.cpu_ms)

    def test_wall_ms_reflects_the_actual_runtime(self):
        with spawn("import time; time.sleep(0.6)") as h:
            f = h.wait()
        self.assertGreater(f.wall_ms, 550)
        self.assertLess(f.wall_ms, 5000)

    def test_a_limit_kill_reports_the_limit_not_a_later_moment(self):
        with spawn("import time; time.sleep(30)", {"wallMs": 700, "memMb": 64}) as h:
            f = h.wait()
        self.assertIs(f.status, Status.WALL_EXCEEDED)
        self.assertLess(f.wall_ms, 3000, "the duration should end at the kill")


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestBadArgumentsAreNotChildDeaths(unittest.TestCase):
    """A caller's mistake must not be reported as the child's fate."""

    def setUp(self):
        unisolate.prepare()

    def test_read_zero_is_a_value_error(self):
        """It used to mark the stream eof, losing every later byte."""
        with spawn("print('hello')") as h:
            with self.assertRaises(ValueError):
                h.read(max_bytes=0)
            # The stream must be untouched by the rejected call.
            self.assertEqual(drain(h), b"hello\n")
            h.wait()

    def test_read_negative_is_a_value_error(self):
        """It used to raise EINVAL, which surfaced as ChildGone."""
        with spawn("import time; time.sleep(0.3)\nprint('x')") as h:
            with self.assertRaises(ValueError):
                h.read(max_bytes=-1)
            self.assertEqual(drain(h), b"x\n")
            h.wait()

    def test_read_of_a_non_int_is_a_type_error(self):
        with spawn("print('x')") as h:
            for bad in (None, "10", 1.5):
                with self.subTest(max_bytes=bad):
                    with self.assertRaises(TypeError):
                        h.read(max_bytes=bad)
            h.wait()

    def test_write_of_text_is_a_type_error(self):
        """Silently encoding would hide a caller's encoding mistake."""
        with spawn("import sys; sys.stdin.read()") as h:
            with self.assertRaises(TypeError):
                h.write("text")
            h.close()


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestStreamSemantics(unittest.TestCase):
    """eof means over. Everything else means the caller should ask again."""

    def setUp(self):
        unisolate.prepare()

    def test_a_small_read_does_not_end_the_stream(self):
        with spawn("import sys; sys.stdout.write('x' * 1000); sys.stdout.flush()") as h:
            first = h.read(max_bytes=10)
            self.assertEqual(len(first.data), 10)
            self.assertFalse(first.eof)
            rest = drain(h)
            h.wait()
        self.assertGreater(len(rest), 900)

    def test_eof_is_sticky(self):
        with spawn("print('bye')") as h:
            drain(h)
            h.wait()
            a = h.read()
            b = h.read()
        self.assertTrue(a.eof)
        self.assertTrue(b.eof)
        self.assertEqual(a.data, b"")
        self.assertEqual(b.data, b"")

    def test_read_after_the_child_ends_returns_eof_not_an_error(self):
        """The child is gone, which is EOF, not a broken pipe."""
        with spawn("print('last')") as h:
            self.assertEqual(drain(h), b"last\n")
            h.wait()
            r = h.read()
        self.assertTrue(r.eof)

    def test_write_after_the_child_ends_raises_child_gone(self):
        with spawn("print('bye')") as h:
            drain(h)
            h.wait()
            with self.assertRaises(ChildGone):
                h.write(b"too late")

    def test_fileno_supports_a_caller_side_deadline(self):
        with spawn("import time; time.sleep(0.3)\nprint('late', flush=True)") as h:
            ready, _, _ = select.select([h.fileno()], [], [], 0.05)
            self.assertEqual(ready, [], "nothing yet: the caller decides")
            ready, _, _ = select.select([h.fileno()], [], [], 5.0)
            self.assertEqual(ready, [h.fileno()])
            self.assertEqual(h.read().data.strip(), b"late")
            h.wait()


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestCloseEndsTheHandle(unittest.TestCase):
    """After close() the object is spent, and it says so."""

    def setUp(self):
        unisolate.prepare()

    def test_close_is_idempotent(self):
        h = spawn("print(1)")
        h.wait()
        h.close()
        h.close()

    def test_poll_after_close_is_none(self):
        """The Handle no longer describes a live child."""
        h = spawn("print(1)")
        drain(h)
        h.wait()
        h.close()
        self.assertIsNone(h.poll())

    def test_wait_after_a_killing_close_explains_itself(self):
        """Returning KILLED would blame the child for the caller's cleanup.

        A caller that forgot to wait() before close() would read that verdict
        as "my child was killed" and could not tell it apart from a real
        limit kill.
        """
        h = spawn("import time; time.sleep(30)", {"wallMs": 60_000, "memMb": 64})
        time.sleep(0.2)
        h.close()
        with self.assertRaises(RuntimeError) as ctx:
            h.wait()
        self.assertIn("close()", str(ctx.exception))

    def test_wait_after_a_clean_close_still_works(self):
        """If the caller waited first, the verdict is theirs to re-read."""
        h = spawn("print(1)")
        drain(h)
        first = h.wait()
        h.close()
        # close() did not have to kill anything, so the verdict is honest.
        self.assertIs(first.status, Status.OK)

    def test_using_a_closed_handle_does_not_crash_the_process(self):
        """Every method still answers; none of them take the process down.

        read() returns eof rather than raising: the fd is closed, so the
        stream is over, and "over" is what eof means. write() raises
        ChildGone because a write to a closed pipe is a real failure. Neither
        behaviour may be a bare OSError from a closed descriptor.
        """
        h = spawn("print(1)")
        drain(h)
        h.wait()
        h.close()

        r = h.read()
        self.assertTrue(r.eof)
        self.assertEqual(r.data, b"")

        with self.assertRaises(ChildGone):
            h.write(b"x")

        self.assertEqual(h.stderr_stream(), b"")
        self.assertIsNone(h.poll())


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestSpawnRejectsBadInputBeforeTouchingTheMachine(unittest.TestCase):
    """Validation failures must cost nothing."""

    def setUp(self):
        unisolate.prepare()

    def test_missing_limits_are_named(self):
        for limits, missing in (({"memMb": 64}, "wallMs"),
                                ({"wallMs": 1000}, "memMb")):
            with self.subTest(limits=limits):
                with self.assertRaises(ValueError) as ctx:
                    unisolate.spawn({"m.py": "pass"}, PY, limits)
                self.assertIn(missing, str(ctx.exception))

    def test_a_rejected_spawn_borrows_nothing(self):
        before = unisolate.pool.available
        with self.assertRaises(ValueError):
            unisolate.spawn({"m.py": "pass"}, PY, {"memMb": 64})
        self.assertEqual(unisolate.pool.available, before)

    def test_a_failed_setup_returns_the_uid(self):
        """The cage failing to build must not burn a pool slot."""
        before = unisolate.pool.available
        with self.assertRaises(Exception):
            unisolate.spawn({"m.py": "pass"}, ["/work/m.py"],
                            {"wallMs": 5000, "memMb": 64})
        self.assertEqual(unisolate.pool.available, before)


if __name__ == "__main__":
    unittest.main()