"""S7: if the host dies, its children must die with it.

    sudo python3 -m unittest tests.test_watchdog -v

The guarantee these tests exist for: unisolate is a library, so the process
enforcing cpuMs and wallMs is the CALLER's process. Kill that process with
SIGKILL and nothing is left to run cgroup.kill. The cgroups outlive it and so
do the children -- one spinning child burns a core forever, with no limit
left that the kernel knows how to enforce.

The mechanism is a death pipe: a watchdog process holds the read end, the
host holds the write end in its process fd table. The whole process dying
closes the write end; a single thread exiting does not. That distinction is
why PR_SET_PDEATHSIG is not used, and it has its own test below.

Every test here kills a real process and inspects real cgroups.
"""

import os
import signal
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import unisolate  # noqa: E402
from unisolate import _watchdog_host, cgroup, config  # noqa: E402


#: A host process that spawns a child, reports where it is, then waits to be
#: killed. This is the caller whose death the watchdog is supposed to notice.
HOST_SCRIPT = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
import unisolate

unisolate.prepare()
h = unisolate.spawn(
    files={"m.py": "import time\ntime.sleep(600)\n"},
    command=["python3", "-u", "-I", "m.py"],
    limits={"wallMs": 600_000, "memMb": 64})
print(f"READY {h._proc.pid} {h._leaf}", flush=True)
time.sleep(600)
'''

#: Same, but the spawn comes from a thread-pool worker that then returns.
#: The child must survive: a worker exiting is not the host exiting. This is
#: the case PR_SET_PDEATHSIG gets wrong.
THREADED_HOST = r'''
import sys, time, threading
sys.path.insert(0, sys.argv[1])
import unisolate

unisolate.prepare()
box = {}

def worker():
    h = unisolate.spawn(
        files={"m.py": "import time\ntime.sleep(600)\n"},
        command=["python3", "-u", "-I", "m.py"],
        limits={"wallMs": 600_000, "memMb": 64})
    box["h"] = h
    print(f"READY {h._proc.pid} {h._leaf}", flush=True)

t = threading.Thread(target=worker)
t.start()
t.join()          # the worker exits here; its thread is gone
box["h"].wait()   # the host is still alive and supervising
'''


def repo_src():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")


def start_host(script=HOST_SCRIPT, timeout=20.0):
    """Start a host process and wait for its READY line.

    stderr is a PIPE here, but only read on the failure path via communicate(),
    which closes the stream rather than blocking on a live one.
    """
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", script, repo_src()],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if line.startswith("READY"):
            _, pid, leaf = line.split()
            return proc, int(pid), leaf
        if not line and proc.poll() is not None:
            break
    out, err = proc.communicate(timeout=10)
    raise AssertionError(f"host did not start: {err or out}")


def wait_gone(pid, seconds=10.0):
    """True when /proc/<pid> is gone or a zombie."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            state = open(f"/proc/{pid}/stat").read().split()[2]
            if state in ("Z", "X"):
                return True
        except FileNotFoundError:
            return True
        time.sleep(0.05)
    return False


def _alive(pid: int) -> bool:
    """True when the process exists and is not a zombie. O(1), no polling."""
    try:
        return open(f"/proc/{pid}/stat").read().split()[2] not in ("Z", "X")
    except (FileNotFoundError, IndexError):
        return False


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestHostDeath(unittest.TestCase):
    def setUp(self):
        unisolate.prepare()
        _watchdog_host.reset_for_tests()

    def tearDown(self):
        _watchdog_host.reset_for_tests()
        cgroup.sweep_orphans()

    def test_sigkill_of_the_host_kills_the_child(self):
        """The headline guarantee."""
        host, child_pid, leaf = start_host()
        try:
            self.assertFalse(wait_gone(child_pid, 0.1), "precondition: child is alive")
            os.kill(host.pid, signal.SIGKILL)
            host.wait(timeout=10)

            self.assertTrue(wait_gone(child_pid, 10.0),
                            "the child outlived its host -- the watchdog did not fire")
            self.assertTrue(wait_gone_or_removed(leaf), "the cgroup should be cleaned up")
        finally:
            if host.poll() is None:
                host.kill()

    def test_the_watchdog_also_removes_the_directories(self):
        host, child_pid, leaf = start_host()
        subtree = os.path.dirname(leaf)
        try:
            os.kill(host.pid, signal.SIGKILL)
            host.wait(timeout=10)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and os.path.isdir(leaf):
                time.sleep(0.05)
            self.assertFalse(os.path.isdir(leaf), "the leaf should be gone")
            self.assertFalse(os.path.isdir(subtree), "the host subtree should be gone")
        finally:
            if host.poll() is None:
                host.kill()

    def test_a_sibling_hosts_children_are_untouched(self):
        """The watchdog guards one subtree, not the parent.

        Without the per-host subtree, one eval's death would kill every other
        eval running on the same machine.
        """
        host_a, child_a, leaf_a = start_host()
        host_b, child_b, leaf_b = start_host()
        try:
            self.assertNotEqual(os.path.dirname(leaf_a), os.path.dirname(leaf_b),
                                "each host must get its own subtree")
            os.kill(host_a.pid, signal.SIGKILL)
            host_a.wait(timeout=10)

            self.assertTrue(wait_gone(child_a, 10.0))
            self.assertFalse(wait_gone(child_b, 0.5),
                             "the other host's child must survive")
        finally:
            for h in (host_a, host_b):
                if h.poll() is None:
                    h.kill()

    def test_the_callers_evaluation_group_is_not_removed(self):
        """A budget lives on the parent cgroup; killing it would break the caller."""
        parent = cgroup.create_group(os.path.join(config.CGROUP_ROOT, "wd-parent"))
        script = HOST_SCRIPT.replace(
            "limits={", f"cgroup_parent={parent!r}, limits={{")
        host, child_pid, leaf = start_host(script)
        try:
            self.assertEqual(os.path.dirname(leaf), os.path.join(
                parent, os.path.basename(os.path.dirname(leaf))))
            os.kill(host.pid, signal.SIGKILL)
            host.wait(timeout=10)
            self.assertTrue(wait_gone(child_pid, 10.0))
            self.assertTrue(os.path.isdir(parent), "the caller's group must remain")
        finally:
            if host.poll() is None:
                host.kill()
            cgroup.remove_tree(parent)


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestThreadExitIsNotHostDeath(unittest.TestCase):
    """The property PR_SET_PDEATHSIG gets wrong.

    A caller spawning from a thread-pool worker is entirely ordinary. If the
    mechanism were "kill the child when its parent thread dies", that worker
    finishing would kill a child the host is still supervising.
    """

    def setUp(self):
        unisolate.prepare()
        _watchdog_host.reset_for_tests()

    def tearDown(self):
        _watchdog_host.reset_for_tests()
        cgroup.sweep_orphans()

    def test_a_worker_thread_exiting_does_not_kill_the_child(self):
        host = subprocess.Popen(
            [sys.executable, "-u", "-c", THREADED_HOST, repo_src()],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            deadline = time.monotonic() + 20
            child_pid = None
            while time.monotonic() < deadline:
                line = host.stdout.readline()
                if line.startswith("READY"):
                    child_pid = int(line.split()[1])
                    break
                if not line and host.poll() is not None:
                    break
            self.assertIsNotNone(child_pid, "host never reported a child")

            # The worker thread has returned by now; the host is alive and
            # waiting on the child. The child must still be alive.
            time.sleep(0.5)
            self.assertFalse(wait_gone(child_pid, 0.2),
                             "the child was killed when a worker thread exited")
            self.assertIsNone(host.poll(), "the host is still running, as intended")
        finally:
            host.kill()
            host.wait(timeout=10)


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestWatchdogLifecycle(unittest.TestCase):
    def setUp(self):
        unisolate.prepare()
        _watchdog_host.reset_for_tests()

    def tearDown(self):
        _watchdog_host.reset_for_tests()
        cgroup.sweep_orphans()

    def test_one_watchdog_per_subtree_not_per_spawn(self):
        """Repeated spawns under the same parent reuse one watchdog."""
        with unisolate.spawn({"m.py": "print(1)"}, ["python3", "-u", "-I", "m.py"],
                             {"wallMs": 5000, "memMb": 64}) as h:
            h.read(); h.wait()
        first = _watchdog_host.current()
        self.assertIsNotNone(first)
        pid = first.pid

        with unisolate.spawn({"m.py": "print(2)"}, ["python3", "-u", "-I", "m.py"],
                             {"wallMs": 5000, "memMb": 64}) as h:
            h.read(); h.wait()
        self.assertEqual(_watchdog_host.current().pid, pid,
                         "a second spawn under the same parent must reuse the watchdog")
        self.assertEqual(len(_watchdog_host.all_watchdogs()), 1)

    def test_a_dead_watchdog_is_replaced_on_the_next_spawn(self):
        """If the watchdog itself dies, the next spawn must notice."""
        with unisolate.spawn({"m.py": "print(1)"}, ["python3", "-u", "-I", "m.py"],
                             {"wallMs": 5000, "memMb": 64}) as h:
            h.read(); h.wait()
        wd = _watchdog_host.current()
        old_pid = wd.pid

        os.kill(old_pid, signal.SIGKILL)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and wd.running:
            time.sleep(0.02)
        self.assertFalse(wd.running, "precondition: the watchdog is dead")

        with unisolate.spawn({"m.py": "print(2)"}, ["python3", "-u", "-I", "m.py"],
                             {"wallMs": 5000, "memMb": 64}) as h:
            h.read(); h.wait()
        self.assertNotEqual(_watchdog_host.current().pid, old_pid,
                            "a replacement watchdog must have started")

    def test_the_write_end_is_not_inherited_by_the_child(self):
        """If the child held the write end, the pipe would never close."""
        with unisolate.spawn(
                {"m.py": "import os\nprint(sorted(os.listdir('/proc/self/fd')))\n"},
                ["python3", "-u", "-I", "m.py"],
                {"wallMs": 10000, "memMb": 64}) as h:
            fds = h.read().data.decode().strip()
            h.wait()
        self.assertNotIn("'5'", fds)


#: A host that spawns one child under each of several parents, reports their
#: pids and leaves, then waits to be killed. This is the sandbox's real shape:
#: one evaluation cgroup per game.
MULTI_PARENT_HOST = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
import unisolate
from unisolate import cgroup, config

unisolate.prepare()
pids = []
for i in range(3):
    ev = cgroup.create_group(f"{config.CGROUP_ROOT}/wd-multi-{i}")
    h = unisolate.spawn(
        files={"m.py": "import time\ntime.sleep(600)\n"},
        command=["python3", "-u", "-I", "m.py"],
        limits={"wallMs": 600000, "memMb": 64},
        cgroup_parent=ev)
    pids.append(h._proc.pid)
print("READY", " ".join(str(p) for p in pids), flush=True)
time.sleep(600)
'''


@unittest.skipUnless(os.geteuid() == 0, "needs root")
class TestEveryParentIsGuarded(unittest.TestCase):
    """A process may spawn under several cgroup parents.

    Each parent gets its own subtree, and each subtree needs its own
    watchdog. An earlier version started one watchdog for the first parent
    and silently ignored the rest: measured, after the host was SIGKILLed the
    children in the unguarded subtrees were still running 20 s later, with a
    3 s wall limit that nothing was left to enforce.
    """

    def setUp(self):
        unisolate.prepare()
        _watchdog_host.reset_for_tests()
        for i in range(3):
            path = os.path.join(config.CGROUP_ROOT, f"wd-multi-{i}")
            cgroup.remove_tree(path)

    def tearDown(self):
        _watchdog_host.reset_for_tests()
        for i in range(3):
            path = os.path.join(config.CGROUP_ROOT, f"wd-multi-{i}")
            cgroup.remove_tree(path)
        cgroup.sweep_orphans()

    def test_host_death_kills_children_under_every_parent(self):
        # stderr goes to DEVNULL rather than PIPE. A PIPE nobody drains would
        # eventually fill and block the host, and reading it to build an
        # assertion message is itself a blocking read -- that is how this test
        # hung once, at the exact line that tried to explain a failure.
        host = subprocess.Popen(
            [sys.executable, "-u", "-c", MULTI_PARENT_HOST, repo_src()],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        try:
            deadline = time.monotonic() + 30
            pids = []
            while time.monotonic() < deadline:
                line = host.stdout.readline()
                if line.startswith("READY"):
                    pids = [int(p) for p in line.split()[1:]]
                    break
                if not line and host.poll() is not None:
                    break
            self.assertEqual(len(pids), 3,
                             f"host never reported 3 children (pids={pids})")
            for pid in pids:
                # alive() rather than wait_gone(): wait_gone polls for up to
                # `seconds` and would make this precondition take 0.1 s per
                # pid even when the answer is immediately known.
                self.assertTrue(_alive(pid), f"precondition: child {pid} is not running")

            os.kill(host.pid, signal.SIGKILL)
            host.wait(timeout=10)

            survivors = [pid for pid in pids if not wait_gone(pid, 10.0)]
            self.assertEqual(survivors, [],
                             f"{len(survivors)} of 3 children outlived the host; "
                             f"only the first parent's subtree was guarded")
        finally:
            if host.poll() is None:
                host.kill()

    def test_each_parent_gets_its_own_watchdog_process(self):
        """Three parents in one process means three watchdogs, not one."""
        script = r'''
import sys
sys.path.insert(0, sys.argv[1])
import unisolate
from unisolate import _watchdog_host, cgroup, config

unisolate.prepare()
for i in range(3):
    ev = cgroup.create_group(f"{config.CGROUP_ROOT}/wd-count-{i}")
    with unisolate.spawn({"m.py": "print(1)"},
                         ["python3", "-u", "-I", "m.py"],
                         {"wallMs": 5000, "memMb": 64},
                         cgroup_parent=ev) as h:
        h.read(); h.wait()
print("WATCHDOGS", len(_watchdog_host.all_watchdogs()), flush=True)
print("PIDS", " ".join(str(w.pid) for w in _watchdog_host.all_watchdogs()), flush=True)
'''
        for i in range(3):
            cgroup.remove_tree(os.path.join(config.CGROUP_ROOT, f"wd-count-{i}"))
        try:
            r = subprocess.run([sys.executable, "-u", "-c", script, repo_src()],
                               capture_output=True, text=True, timeout=120)
            counts = [ln for ln in r.stdout.splitlines() if ln.startswith("WATCHDOGS")]
            self.assertTrue(counts, r.stdout + r.stderr)
            self.assertEqual(counts[0].split()[1], "3",
                             f"expected one watchdog per parent, got: {counts[0]}")

            pid_line = [ln for ln in r.stdout.splitlines() if ln.startswith("PIDS")][0]
            wd_pids = pid_line.split()[1:]
            self.assertEqual(len(set(wd_pids)), 3, f"watchdogs must be distinct: {wd_pids}")
        finally:
            for i in range(3):
                cgroup.remove_tree(os.path.join(config.CGROUP_ROOT, f"wd-count-{i}"))


def wait_gone_or_removed(path):
    """A cgroup path is 'gone' when the directory is removed."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not os.path.isdir(path):
            return True
        time.sleep(0.05)
    return False


if __name__ == "__main__":
    unittest.main()