"""Realistic scenarios: a caller doing what a caller will actually do.

    sudo python3 -m unittest tests.test_realistic -v

The other test files check one function at a time. This one wires the pieces
together the way a consumer will: create an evaluation cgroup with a memory
budget, start two children in it, make them talk, enforce limits, tear it all
down. It is a rehearsal for spawn(), written out longhand so that S5 can be
measured against something real instead of invented.

What it deliberately does NOT do: build a supervisor thread. Until S5 exists
there is nothing watching a child's CPU or wall clock, so a test that wants a
timeout has to enforce it from the caller side -- exactly what a Judge does
today. The scenarios below are written from the Judge's point of view.

Everything here needs root and a working cgroup tree.
"""

import json
import os
import select
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import unisolate  # noqa: E402
from unisolate import config, cgroup  # noqa: E402
from unisolate.errors import SpawnError  # noqa: E402

#: Where these scenarios build their trees. Distinct from the pool's own
#: leaves so a stray run cannot be confused with real work.
SANDBOX_ROOT = os.path.join(config.CGROUP_ROOT, "realistic")


# --- a caller-side driver, i.e. the shape spawn() will have ---------------


class Child:
    """One child: cgroup leaf, uid slot, pipes, and a way to talk to it.

    Longhand version of what Handle will encapsulate. The point of writing it
    out here is that these tests exercise the exact call sequence -- create
    leaf, apply limits, start shim, hand over spec, talk, kill, reap, release
    -- rather than a convenience wrapper that could hide an ordering trap.
    """

    def __init__(self, files, command, *, parent, mem_mb=256, proc_limit=None,
                 slot=None, stderr_cap=8192):
        self.leaf = cgroup.create_leaf(parent, cgroup.LEAF_PREFIX + f"p{self._seq()}")
        cgroup.apply_limits(self.leaf, mem_mb=mem_mb, proc_limit=proc_limit)

        self.slot = slot or unisolate.pool.borrow()
        name, uid, gid = self.slot

        self._stdin_r, self._stdin_w = os.pipe()
        self._stdout_r, self._stdout_w = os.pipe()
        self._rx = b""          # bytes read but not yet returned to the caller
        self._stderr_r, self._stderr_w = os.pipe()

        spec_r, spec_w = os.pipe()
        err_r, err_w = os.pipe()

        self.proc = subprocess.Popen(
            [sys.executable, "-S", "-B", config.SHIM_PATH,
             str(spec_r), str(err_w), str(uid), str(gid), self.leaf, "--"] + command,
            stdin=self._stdin_r, stdout=self._stdout_w, stderr=self._stderr_w,
            pass_fds=(spec_r, err_w), close_fds=True)
        os.close(spec_r)
        os.close(err_w)
        os.close(self._stdin_r)
        os.close(self._stdout_w)
        os.close(self._stderr_w)

        os.write(spec_w, json.dumps({"files": files, "workDir": config.WORK_DIR}).encode())
        os.close(spec_w)

        self.setup_error = os.read(err_r, 65536)
        os.close(err_r)

        self.stderr_tail = b""
        self._stderr_cap = stderr_cap
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()

        self._reason = None
        self.started_at = time.monotonic()

    _counter = 0

    @classmethod
    def _seq(cls):
        cls._counter += 1
        return cls._counter

    # --- talking ----------------------------------------------------------

    def write_line(self, text: str) -> None:
        os.write(self._stdin_w, (text + "\n").encode())

    def read_line(self, timeout: float = 5.0) -> str | None:
        """One line from stdout, or None if the timeout expires first.

        A caller-side read deadline is what a Judge uses to decide "this
        player is thinking too long" -- unisolate has no read timeout, by
        design (architecture doc §2.2a).

        Whatever arrived after the newline is kept for the next call. A naive
        version read a pipe-sized chunk, returned the first line, and threw
        the rest away -- which silently loses data whenever the child writes
        faster than one line per read.
        """
        deadline = time.monotonic() + timeout
        while b"\n" not in self._rx:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            ready, _, _ = select.select([self._stdout_r], [], [], remaining)
            if not ready:
                return None
            chunk = os.read(self._stdout_r, 4096)
            if not chunk:
                line, self._rx = self._rx, b""
                return line.decode().strip() or None
            self._rx += chunk
        line, self._rx = self._rx.split(b"\n", 1)
        return line.decode()

    def read_chunk(self, timeout: float = 5.0) -> bytes | None:
        """Raw bytes, as soon as any are available, or None on timeout.

        The bulk counterpart to read_line: used where the point is to drain a
        flood rather than to parse a protocol.
        """
        if self._rx:
            out, self._rx = self._rx, b""
            return out
        deadline = time.monotonic() + timeout
        remaining = deadline - time.monotonic()
        ready, _, _ = select.select([self._stdout_r], [], [], max(0.0, remaining))
        if not ready:
            return None
        chunk = os.read(self._stdout_r, 65536)
        return chunk if chunk else None

    def close_stdin(self) -> None:
        if self._stdin_w >= 0:
            os.close(self._stdin_w)
            self._stdin_w = -1

    # --- ending -----------------------------------------------------------

    def wait(self, timeout: float = 20.0) -> int:
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.kill()
            return self.proc.wait(timeout=10)

    def kill(self) -> None:
        if self._reason is None:
            self._reason = "killed by caller"
        cgroup.kill(self.leaf)
        self.close_stdin()

    def cpu_ms(self) -> float | None:
        us = cgroup.read_cpu_usec(self.leaf)
        return None if us is None else us / 1000.0

    def oom(self) -> bool:
        return cgroup.oom_killed(self.leaf)

    def close(self) -> None:
        self.close_stdin()
        if self.proc.poll() is None:
            self.kill()
            self.proc.wait(timeout=10)
        self._stderr_thread.join(timeout=5)
        for fd in (self._stdout_r, self._stderr_r):
            try:
                os.close(fd)
            except OSError:
                pass
        cgroup.kill(self.leaf)
        cgroup.remove(self.leaf)
        unisolate.pool.release(self.slot)

    # --- internals --------------------------------------------------------

    def _drain_stderr(self) -> None:
        """Nobody else reads stderr, so an unread pipe would block the child."""
        try:
            while True:
                chunk = os.read(self._stderr_r, 4096)
                if not chunk:
                    return
                self.stderr_tail = (self.stderr_tail + chunk)[-self._stderr_cap:]
        except OSError:
            return


def make_eval(name: str, mem_mb: int | None = None) -> str:
    """A caller-owned evaluation cgroup, optionally with a memory budget.

    This is what a sandbox does per evaluation: one parent cgroup whose
    memory.max is the budget for the whole game, with the individual players
    constrained underneath it.

    create_group rather than os.makedirs, because a bare directory in
    cgroupfs has no memory.max to write to -- the controller files only
    appear once the parent delegates them.
    """
    path = cgroup.create_group(os.path.join(SANDBOX_ROOT, name))
    if mem_mb is not None:
        with open(os.path.join(path, "memory.max"), "w") as f:
            f.write(f"{mem_mb}M")
    return path


def teardown(path: str) -> None:
    if not os.path.isdir(path):
        return
    for name in os.listdir(path):
        sub = os.path.join(path, name)
        if os.path.isdir(sub):
            teardown(sub)
    cgroup.kill(path)
    cgroup.remove(path)


# --- a game to play -------------------------------------------------------

GOMOKU_PLAYER = r'''
import sys

size = 15
taken = set()
candidate = 0

for line in sys.stdin:
    parts = line.split()
    if not parts:
        continue
    verb = parts[0]

    if verb == "SIZE":
        size = int(parts[1])
        taken.clear()
        candidate = 0
        print("READY", flush=True)

    elif verb == "OPP":
        taken.add((int(parts[1]), int(parts[2])))

    elif verb == "MOVE":
        # Deterministic: walk the board in order and take the first free
        # square. No strategy, but a legal move and an honest protocol.
        while candidate < size * size:
            x, y = candidate % size, candidate // size
            candidate += 1
            if (x, y) not in taken:
                taken.add((x, y))
                print(f"{x} {y}", flush=True)
                break
        else:
            print("PASS", flush=True)

    elif verb == "END":
        print("BYE", flush=True)
        break
'''

CHATTY_PLAYER = r'''
import sys, time
# Writes far more than a pipe will hold, then reports how far it got.
sent = 0
try:
    while sent < 200_000:
        sys.stdout.write("x" * 100 + "\n")
        sys.stdout.flush()
        sent += 101
except BrokenPipeError:
    pass
print(f"SENT {sent}", flush=True)
'''

BURNER = r'''
import sys, time
while True:
    pass
'''

SLEEPER = r'''
import sys, time
print("sleeping", flush=True)
time.sleep(300)
'''

HOG = r'''
import sys
n = int(sys.argv[1]) if len(sys.argv) > 1 else 400
a = bytearray(n * 1024 * 1024)
for i in range(0, len(a), 4096):
    a[i] = 1
print("ALLOCATED", flush=True)
'''

#: Allocate, then hold. Needed whenever two children must be over budget at
#: the same moment -- a budget only binds on what coexists. Without the hold,
#: the first child finishes and frees before the second starts, so a 300 MB
#: budget happily accommodates 2 x 200 MB one after the other.
HOLDS_MEMORY = r'''
import sys, time
n = int(sys.argv[1]) if len(sys.argv) > 1 else 200
a = bytearray(n * 1024 * 1024)
for i in range(0, len(a), 4096):
    a[i] = 1
print("HOLDING", flush=True)
time.sleep(20)
'''

FORKER = r'''
import subprocess, sys, time
made = 0
for _ in range(100):
    try:
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        made += 1
    except OSError:
        break
print(f"FORKED {made}", flush=True)
time.sleep(2)
'''

MISCHIEF = r'''
import sys, time
print("READY", flush=True)
# Try to reach the opponent, whose pid arrives on stdin.
line = sys.stdin.readline().strip()
if not line:
    sys.exit(0)
target = int(line)
results = {}
try:
    import os
    os.kill(target, 0)
    results["kill"] = "ALLOWED"
except PermissionError:
    results["kill"] = "blocked"
except ProcessLookupError:
    results["kill"] = "gone"
try:
    open(f"/proc/{target}/environ", "rb").read()
    results["environ"] = "ALLOWED"
except (PermissionError, FileNotFoundError):
    results["environ"] = "blocked"
import json
print(json.dumps(results), flush=True)
'''


# ---------------------------------------------------------------------------
@unittest.skipUnless(os.geteuid() == 0, "needs root")
class RealisticTest(unittest.TestCase):
    def setUp(self):
        cgroup.ensure_root()
        unisolate.pool.prepare()
        teardown(SANDBOX_ROOT)
        os.makedirs(SANDBOX_ROOT, exist_ok=True)

    def tearDown(self):
        teardown(SANDBOX_ROOT)

    def player(self, parent, source, command=None, **kw):
        files = {"main.py": source}
        return Child(files, command or ["python3", "-u", "-I", "main.py"],
                     parent=parent, **kw)


# --- 1. one shot, like a scored submission --------------------------------
class TestSingleShot(RealisticTest):
    def test_compute_and_exit(self):
        """The AHC shape: read input, compute, print, exit."""
        ev = make_eval("single")
        src = (
            "import sys\n"
            "n = int(sys.stdin.readline())\n"
            "print(sum(range(n)))\n"
        )
        c = self.player(ev, src, mem_mb=128)
        self.assertEqual(c.setup_error, b"", c.setup_error)
        c.write_line("100")
        c.close_stdin()
        self.assertEqual(c.read_line(), "4950")
        self.assertEqual(c.wait(), 0)
        self.assertIsNotNone(c.cpu_ms())
        c.close()

    def test_nonzero_exit_is_visible(self):
        ev = make_eval("exit")
        c = self.player(ev, "import sys; sys.exit(3)\n")
        self.assertEqual(c.wait(), 3)
        c.close()


# --- 2. a real turn-based game --------------------------------------------
class TestGomoku(RealisticTest):
    def test_two_players_play_ten_turns(self):
        ev = make_eval("gomoku", mem_mb=512)
        black = self.player(ev, GOMOKU_PLAYER)
        white = self.player(ev, GOMOKU_PLAYER)

        for c in (black, white):
            self.assertEqual(c.setup_error, b"", c.setup_error)
            c.write_line("SIZE 15")
            self.assertEqual(c.read_line(), "READY")

        moves = []
        for turn in range(10):
            mover, other = (black, white) if turn % 2 == 0 else (white, black)
            mover.write_line("MOVE")
            move = mover.read_line()
            self.assertIsNotNone(move, f"no move on turn {turn}")
            self.assertNotIn(move, moves, f"{move} played twice")
            moves.append(move)
            x, y = move.split()
            other.write_line(f"OPP {x} {y}")

        for c in (black, white):
            c.write_line("END")
            self.assertEqual(c.read_line(), "BYE")
            self.assertEqual(c.wait(), 0)
        for c in (black, white):
            c.close()

        self.assertEqual(len(set(moves)), 10)

    def test_a_player_can_be_replaced_mid_game(self):
        """A Judge deciding player A lost must be able to end just that one."""
        ev = make_eval("replace")
        a = self.player(ev, SLEEPER)
        self.assertEqual(a.read_line(), "sleeping")

        b = self.player(ev, GOMOKU_PLAYER)
        b.write_line("SIZE 15")
        self.assertEqual(b.read_line(), "READY")

        a.kill()
        self.assertNotEqual(a.wait(), 0)
        a.close()

        # B is unaffected by A's death: different uid, different cgroup.
        b.write_line("END")
        self.assertEqual(b.read_line(), "BYE")
        self.assertEqual(b.wait(), 0)
        b.close()


# --- 3. limits, enforced the way a Judge enforces them --------------------
class TestLimits(RealisticTest):
    def test_busy_loop_is_visible_in_cpu_time(self):
        """No supervisor yet, so the caller watches cpu.stat itself."""
        ev = make_eval("cpu")
        c = self.player(ev, BURNER)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if (c.cpu_ms() or 0) > 200:
                break
            time.sleep(0.01)
        self.assertGreater(c.cpu_ms(), 200, "cpu.stat should keep climbing")
        c.kill()
        c.wait()
        c.close()

    def test_sleeper_uses_no_cpu_but_does_not_die(self):
        """The reason a wall clock is mandatory: CPU time never moves."""
        ev = make_eval("sleep")
        c = self.player(ev, SLEEPER)
        self.assertEqual(c.read_line(), "sleeping")
        time.sleep(1.0)
        self.assertEqual(c.cpu_ms() < 200, True, "a sleeping child burns ~no CPU")
        self.assertIsNone(c.proc.poll(), "and is still alive")
        c.kill()
        self.assertNotEqual(c.wait(), 0)
        c.close()

    def test_memory_hog_is_killed_by_the_kernel(self):
        ev = make_eval("mem")
        c = self.player(ev, HOG, ["python3", "-u", "-I", "main.py", "400"], mem_mb=64)
        self.assertIsNone(c.read_line(timeout=20), "should never reach ALLOCATED")
        self.assertNotEqual(c.wait(), 0)
        self.assertTrue(c.oom(), "memory.events should record the oom kill")
        c.close()

    def test_a_fork_bomb_is_capped(self):
        ev = make_eval("fork")
        c = self.player(ev, FORKER, proc_limit=12)
        line = c.read_line(timeout=20)
        self.assertIsNotNone(line)
        forked = int(line.split()[1])
        self.assertLess(forked, 100, f"pids.max=12 should stop it, forked {forked}")
        c.kill()
        c.wait()
        c.close()

    def test_evaluation_budget_caps_the_whole_game(self):
        """The caller's budget, not unisolate's: two players, 300 MB together.

        Both children must hold their memory AT THE SAME TIME for the budget
        to bind -- which is the realistic case: a game has both players
        alive, not one after the other. Without the hold, the first finishes
        and frees before the second starts allocating, and 400 MB "fits" in
        300 MB because it never coexists.
        """
        ev = make_eval("budget", mem_mb=300)
        hold = HOLDS_MEMORY
        a = self.player(ev, hold, ["python3", "-u", "-I", "main.py", "200"], mem_mb=256)
        b = self.player(ev, hold, ["python3", "-u", "-I", "main.py", "200"], mem_mb=256)

        # Wait until both are holding, or until one has died trying.
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if a.proc.poll() is not None and b.proc.poll() is not None:
                break
            time.sleep(0.05)

        a.wait(timeout=60)
        b.wait(timeout=60)

        with open(os.path.join(ev, "memory.peak")) as f:
            peak_mib = int(f.read()) // 1024 // 1024
        self.assertLessEqual(peak_mib, 330, f"budget held at 300 MiB, peaked {peak_mib}")

        # With 400 MB requested against a 300 MB budget and both holding,
        # at least one cannot have finished.
        stopped = [c for c in (a, b) if c.proc.returncode != 0]
        self.assertGreaterEqual(len(stopped), 1,
                                "both children held 200 MB against a 300 MB budget; "
                                "one of them must have been stopped")
        for c in (a, b):
            c.close()


# --- 4. isolation between two players of the same game -------------------
class TestIsolation(RealisticTest):
    def test_players_cannot_see_or_signal_each_other(self):
        """Not despite sharing a game -- because they hold different pool slots."""
        ev = make_eval("isolation")
        victim = self.player(ev, SLEEPER)
        self.assertEqual(victim.read_line(), "sleeping")

        attacker = self.player(ev, MISCHIEF)
        self.assertEqual(attacker.read_line(), "READY")
        attacker.write_line(str(victim.proc.pid))
        verdict = json.loads(attacker.read_line())

        self.assertEqual(verdict["kill"], "blocked", verdict)
        self.assertEqual(verdict["environ"], "blocked", verdict)

        attacker.close()
        victim.close()

    def test_players_get_different_uids(self):
        ev = make_eval("slots")
        a = self.player(ev, "import os; print(os.getuid())\n")
        b = self.player(ev, "import os; print(os.getuid())\n")
        self.assertNotEqual(a.read_line(), b.read_line())
        a.wait(); b.wait()
        a.close(); b.close()


# --- 5. four games at once ------------------------------------------------
class TestConcurrency(RealisticTest):
    def test_four_games_eight_children(self):
        games = [make_eval(f"game{i}", mem_mb=400) for i in range(4)]
        pairs = []
        for g in games:
            black = self.player(g, GOMOKU_PLAYER, mem_mb=128)
            white = self.player(g, GOMOKU_PLAYER, mem_mb=128)
            pairs.append((black, white))

        for black, white in pairs:
            for c in (black, white):
                self.assertEqual(c.setup_error, b"", c.setup_error)
                c.write_line("SIZE 15")
                self.assertEqual(c.read_line(), "READY")

        for turn in range(5):
            for black, white in pairs:
                mover = black if turn % 2 == 0 else white
                mover.write_line("MOVE")
                self.assertIsNotNone(mover.read_line())

        uids = {c.slot[1] for pair in pairs for c in pair}
        self.assertEqual(len(uids), 8, "eight children, eight distinct uids")
        before = unisolate.pool.available

        for pair in pairs:
            for c in pair:
                c.write_line("END")
                c.read_line()
                c.wait()
                c.close()

        self.assertEqual(unisolate.pool.available, before + 8,
                         "every slot must come back")

    def test_exhausting_the_pool_is_a_clean_error(self):
        """Borrow the whole pool, then ask for one more."""
        ev = make_eval("exhaust")
        before = unisolate.pool.available
        held = [self.player(ev, "import time; time.sleep(60)\n", mem_mb=32)
                for _ in range(before)]
        with self.assertRaises(SpawnError) as ctx:
            self.player(ev, "pass\n", mem_mb=32)
        self.assertEqual(ctx.exception.reason, "no_free_uid")
        for c in held:
            c.close()
        self.assertEqual(unisolate.pool.available, before)


# --- 6. misbehaving children ---------------------------------------------
class TestMisbehaviour(RealisticTest):
    def test_a_flooding_child_is_stopped_by_backpressure_not_by_a_crash(self):
        """Unread stdout blocks the child; the caller reads and it resumes."""
        ev = make_eval("flood")
        c = self.player(ev, CHATTY_PLAYER, mem_mb=64)

        first = c.read_line(timeout=10)
        self.assertIsNotNone(first, "the child should produce output")
        self.assertEqual(len(first), 100)

        # Read nothing for a moment: the child should block, still alive.
        time.sleep(0.5)
        self.assertIsNone(c.proc.poll(), "backpressure, not death")

        # Drain in bulk. read_line() consumes at pipe granularity and would
        # need thousands of round trips to reach the SENT line at 200 KB;
        # reading whole chunks is both faster and closer to what a real judge
        # does with a chatty player.
        buf = b""
        deadline = time.monotonic() + 30
        while b"SENT " not in buf and time.monotonic() < deadline:
            chunk = c.read_chunk(timeout=5)
            if chunk is None:
                break
            buf += chunk
        self.assertIn(b"SENT ", buf, f"never saw SENT after {len(buf)} bytes")
        sent = int(buf.rsplit(b"SENT ", 1)[1].split()[0])
        self.assertGreater(sent, 0, "the child got somewhere before blocking")
        c.close()

    def test_a_child_that_ignores_end_is_killed_at_teardown(self):
        ev = make_eval("stubborn")
        c = self.player(ev, BURNER)
        time.sleep(0.3)
        c.close()
        self.assertIsNotNone(c.proc.poll(), "close() must not leave it running")
        self.assertEqual(cgroup.procs(c.leaf) if os.path.isdir(c.leaf) else [], [])

    def test_a_child_that_closes_stdin_early_is_handled(self):
        ev = make_eval("early")
        c = self.player(ev, "print('done'); import sys; sys.exit(0)\n")
        self.assertEqual(c.read_line(), "done")
        self.assertEqual(c.wait(), 0)
        # Writing to a dead child is an error, not a hang.
        with self.assertRaises(BrokenPipeError):
            c.write_line("too late")
        c.close()


# --- 7. hygiene -----------------------------------------------------------
class TestHygiene(RealisticTest):
    def test_nothing_is_left_behind(self):
        ev = make_eval("hygiene")
        before = unisolate.pool.available
        c = self.player(ev, "print('x')\n")
        c.read_line()
        c.wait()
        c.close()
        self.assertEqual(unisolate.pool.available, before, "the slot must come back")
        self.assertFalse(os.path.isdir(c.leaf), "the leaf must be gone")

    def test_a_crashed_caller_leaves_work_for_the_sweep(self):
        """The cgroup outlives the process, which is what makes recovery possible."""
        ev = make_eval("crash")
        c = self.player(ev, SLEEPER)
        self.assertEqual(c.read_line(), "sleeping")

        # Simulate the caller dying: drop every reference without cleanup.
        # What survives is exactly what the real crash would leave.
        self.assertIn(c.proc.pid, cgroup.procs(c.leaf))

        # A later run sweeps it: kill, then remove.
        cgroup.kill(c.leaf)
        self.assertEqual(cgroup.procs(c.leaf), [])
        self.assertTrue(cgroup.remove(c.leaf))
        c.proc.wait(timeout=10)
        os.close(c._stdin_w)
        os.close(c._stdout_r)
        os.close(c._stderr_r)
        unisolate.pool.release(c.slot)


if __name__ == "__main__":
    unittest.main()