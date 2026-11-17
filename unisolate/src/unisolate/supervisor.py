"""The supervisor thread: the only thing that makes limits real.

One thread per child. It owns `waitpid` and the clock; the caller owns the
pipes. That split is the whole design.

Why a thread at all, instead of checking limits when the caller happens to
call read(): because the caller may not call anything. A child that sleeps
forever, or blocks writing to a stdout nobody reads, sits at zero CPU and
zero memory growth -- no usage-based limit can see it, and if the caller is
also waiting, nobody is looking. Something has to be watching on its own
schedule. That is this thread.

Why waitpid lives here and nowhere else: only one thread may reap a given
child. If read() also tried, the exit status would be consumed by whichever
got there first and the other would hang or get ECHILD. The caller therefore
never calls waitpid; it waits on an Event this thread sets.

The clock is a single monotonic deadline, not a poll. Nothing in cgroupfs
can stop a process after N milliseconds of CPU, but the wall clock needs no
polling at all -- compute the deadline once, sleep until it, then kill.
"""

from __future__ import annotations

import os
import signal
import threading
import time

from . import cgroup
from .config import POLL_INTERVAL_MS
from .facts import Status

#: How long teardown waits for a killed child to actually disappear before
#: giving up. Generous relative to a SIGKILL (instant) but finite, because a
#: thread that blocks forever holds the whole spawn's cleanup hostage.
REAP_TIMEOUT_S = 5.0


class Supervisor:
    """Watches one child and records why it ended.

    Start it after the child is running and in its cgroup. Stop watching by
    calling finish(); the thread exits on its own once the child is reaped.

    Thread-safe for the operations callers use (kill, wait), and no more:
    the reason is written by whichever thread gets there first and never
    rewritten, which is what makes "first reason wins" true rather than
    accidental.
    """

    def __init__(self, pid: int, leaf: str, *, cpu_ms: int | None, wall_ms: int):
        self._pid = pid
        self._leaf = leaf
        self._cpu_limit_us = None if cpu_ms is None else cpu_ms * 1000
        self._wall_limit_s = wall_ms / 1000.0

        self._lock = threading.Lock()
        self._reason: Status | None = None
        self._detail = ""
        self._done = threading.Event()
        self._kill_requested = False

        self._started = time.monotonic()
        self._ended_at: float | None = None
        """Set once, when the supervisor stops watching. See wall_ms."""
        self._thread = threading.Thread(
            target=self._run, name=f"unisolate-supervisor-{pid}", daemon=True)

    # --- lifetime ---------------------------------------------------------

    def start(self) -> None:
        self._thread.start()

    def finish(self, timeout: float | None = REAP_TIMEOUT_S) -> bool:
        """Wait for the thread to stop watching. Idempotent.

        Returns whether it has finished. timeout=None waits indefinitely --
        that is what Handle.wait() uses, and it is safe: the child's wallMs
        guarantees the thread ends, so "forever" is bounded in practice by a
        limit the caller itself set.

        The default timeout stays finite for teardown paths, where the caller
        is already inside a cleanup and blocking forever would be worse than
        proceeding. Two callers, two contracts, one method -- the timeout is
        the parameter that distinguishes them rather than a flag.
        """
        return self._done.wait(timeout)

    def join(self, timeout: float = REAP_TIMEOUT_S) -> None:
        if self._thread.is_alive():
            self._thread.join(timeout)

    @property
    def finished(self) -> bool:
        return self._done.is_set()

    @property
    def reason(self) -> Status | None:
        with self._lock:
            return self._reason

    @property
    def detail(self) -> str:
        with self._lock:
            return self._detail

    # --- control ----------------------------------------------------------

    def kill(self, reason: Status = Status.KILLED, detail: str = "") -> None:
        """Kill the child tree and record why, if nothing has been recorded.

        Called by the caller's kill(), by the wall-clock path, and by CPU
        enforcement. The first caller to arrive sets the reason; later ones
        are no-ops for the record but still kill (a tree that survived one
        cgroup.kill should not survive the next).

        Killing does not wait. Teardown calls finish() to let the thread reap.
        """
        with self._lock:
            if self._reason is None:
                self._reason = reason
                self._detail = detail
            self._kill_requested = True
        cgroup.kill(self._leaf, wait=False)

    # --- the loop ---------------------------------------------------------

    def _run(self) -> None:
        try:
            self._watch()
        except Exception as e:  # noqa: BLE001 -- a dead supervisor is worse than a late one
            with self._lock:
                if self._reason is None:
                    self._reason = Status.INTERNAL_ERROR
                    self._detail = f"supervisor crashed: {e!r}"
            try:
                cgroup.kill(self._leaf, wait=False)
            except Exception:  # noqa: BLE001
                pass
        finally:
            # Freeze the duration before anything else. This is the moment
            # the child stopped being observed, and it is the last moment at
            # which "how long did it run" has one answer.
            self._ended_at = time.monotonic()
            # The event is what every waiter is blocked on, so it must be set
            # even when _reap fails -- and _reap can fail: it opens files in a
            # cgroup that may have been removed under us, and it calls
            # waitpid. A nested try is the difference between "the supervisor
            # thread is gone" and "the supervisor thread is gone AND every
            # caller is blocked forever", because Handle.wait() waits with no
            # timeout by design.
            try:
                self._reap()
            except Exception as e:  # noqa: BLE001
                try:
                    with self._lock:
                        if self._reason is None:
                            self._reason = Status.INTERNAL_ERROR
                            self._detail = f"reap failed: {e!r}"
                except Exception:  # noqa: BLE001
                    pass            # recording why must not prevent the release
            finally:
                self._done.set()

    def _watch(self) -> None:
        deadline = self._started + self._wall_limit_s
        poll_s = POLL_INTERVAL_MS / 1000.0
        base_cpu = cgroup.read_cpu_usec(self._leaf) or 0

        while True:
            with self._lock:
                if self._kill_requested:
                    return          # someone else decided; just reap
            if self._child_exited():
                return              # natural end

            now = time.monotonic()

            # Wall clock: the only limit that catches a child doing nothing.
            if now >= deadline:
                self.kill(Status.WALL_EXCEEDED, f"ran {self._wall_limit_s * 1000:.0f} ms")
                return

            # CPU: cumulative, so it is a level check, not a rate.
            if self._cpu_limit_us is not None:
                used = cgroup.read_cpu_usec(self._leaf)
                if used is not None and (used - base_cpu) >= self._cpu_limit_us:
                    self.kill(Status.CPU_EXCEEDED,
                              f"used {(used - base_cpu) / 1000:.0f} ms of "
                              f"{self._cpu_limit_us / 1000:.0f} ms")
                    return

            # Sleep to whichever comes first: the next CPU sample or the
            # deadline. Never past the deadline, or a tight wall limit would
            # be enforced late by up to one poll interval.
            sleep_for = min(poll_s, max(0.0, deadline - time.monotonic()))
            if sleep_for > 0:
                time.sleep(sleep_for)

    def _child_exited(self) -> bool:
        """Non-blocking exit check. Reaps if it has exited.

        waitpid with WNOHANG is the only reaper, here. Returns True when the
        child is gone -- at which point the exit status has been consumed and
        stored on self.
        """
        try:
            pid, status = os.waitpid(self._pid, os.WNOHANG)
        except ChildProcessError:
            # Already reaped by someone else (should not happen; be explicit).
            with self._lock:
                if self._reason is None:
                    self._reason = Status.INTERNAL_ERROR
                    self._detail = "child disappeared without a status"
            return True

        if pid == 0:
            return False

        self._record_exit(status)
        return True

    def _record_exit(self, wait_status: int) -> None:
        with self._lock:
            if self._reason is not None:
                return              # a limit won the race; keep that verdict
            if os.WIFSIGNALED(wait_status):
                sig = os.WTERMSIG(wait_status)
                if cgroup.oom_killed(self._leaf):
                    # The kernel killed it. Distinguishable from any other
                    # signal-9 death only by memory.events, which is why the
                    # check lives here and not in the caller.
                    self._reason = Status.MEM_EXCEEDED
                    self._detail = "killed by the kernel after exceeding memory.max"
                elif sig == signal.SIGKILL:
                    self._reason = Status.KILLED
                    self._detail = "SIGKILL from outside unisolate"
                else:
                    self._reason = Status.SIGNALED
                    self._detail = f"died from signal {signal.Signals(sig).name}"
            else:
                code = os.WEXITSTATUS(wait_status)
                if code == 0:
                    self._reason = Status.OK
                    self._detail = "exited 0"
                else:
                    self._reason = Status.NONZERO_EXIT
                    self._detail = f"exited {code}"

    def _reap(self) -> None:
        """Make sure the child is dead and reaped, whatever happened above."""
        if not self._child_exited():
            with self._lock:
                if self._reason is None:
                    self._reason = Status.INTERNAL_ERROR
                    self._detail = "supervisor stopped while the child was alive"
            try:
                cgroup.kill(self._leaf, wait=False)
            except Exception:  # noqa: BLE001
                pass
            deadline = time.monotonic() + REAP_TIMEOUT_S
            while time.monotonic() < deadline:
                if self._child_exited():
                    break
                time.sleep(0.01)

    # --- accessors for the caller ----------------------------------------

    @property
    def wall_ms(self) -> float:
        """How long the child ran, in milliseconds.

        Frozen at the moment the supervisor stopped watching. Before that it
        is the running elapsed time; after, it must not keep climbing -- a
        Facts object is a record of something that already happened, and a
        number that differs between two poll() calls misrepresents it. Before
        this was a live subtraction, two waits on the same Handle reported
        different durations two seconds apart.
        """
        ended = self._ended_at
        if ended is None:
            return (time.monotonic() - self._started) * 1000.0
        return (ended - self._started) * 1000.0

    @property
    def pid(self) -> int:
        return self._pid