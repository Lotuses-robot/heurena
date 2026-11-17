"""The host side of the watchdog: one per subtree, started on first use.

Companion to watchdog.py. This file owns the write ends, and the ownership is
the entire mechanism: the fd lives in the process fd table, so it survives
any single thread exiting and closes only when the whole process is gone.

**One watchdog per subtree, not one per process.** An earlier version started
a single watchdog for the first cgroup_parent it saw and silently ignored
every later one -- so a caller spawning under three evaluation cgroups had
one guarded subtree and two that were merely created. Measured: after the
host was SIGKILLed, the children in the unguarded subtrees were still running
twenty seconds later with a 3000 ms wall limit, which means no limit at all
was enforcing them. The supervisor that would have killed them lived in the
dead process.

The cost is one small idle process per cgroup_parent in use. For a sandbox
that runs one evaluation cgroup per game that is a handful, not a flood; if
that ever changes, the upgrade is a single watchdog with a registry, not a
different shape.

Each watchdog is independent: its own pipe, its own read fd, its own
process. That is what makes "kill -9 the host, everything dies" true for
every subtree rather than for whichever one happened to be spawned first.
"""

from __future__ import annotations

import atexit
import os
import subprocess
import sys
import threading
import uuid

from .config import SHIM_PATH

#: Sits next to shim.py in the installed package.
WATCHDOG_PATH = os.path.join(os.path.dirname(SHIM_PATH), "watchdog.py")


class Watchdog:
    """Owns the write end of one death pipe and the watchdog process.

    Started lazily by spawn(). The write end is never closed explicitly:
    closing it would look exactly like the host dying, and the watchdog would
    kill a subtree that is about to be cleaned up properly anyway. The
    process exiting closes it, which is the signal we want -- so atexit is
    used only to reap the child, not to signal it.
    """

    def __init__(self, subtree: str) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._write_fd = -1
        self.subtree = subtree

    # --- lifetime ---------------------------------------------------------

    def ensure(self) -> None:
        """Start the watchdog if it is not already running.

        Idempotent, and cheap when already running: one poll(). Called from
        every spawn because a watchdog that died between spawns would
        otherwise leave the next child unprotected, and nothing else would
        notice.

        The subtree is fixed at construction. A Watchdog that could be told a
        different subtree later would be exactly the bug this class was split
        to fix: one process asked to guard several directories, guarding one.
        """
        with self._lock:
            if self._alive():
                return
            self._start()

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _start(self) -> None:
        read_fd, write_fd = os.pipe()

        try:
            proc = subprocess.Popen(
                [sys.executable, "-S", "-B", WATCHDOG_PATH, self.subtree, str(read_fd)],
                # The read end is the only fd it gets. Everything else --
                # including the write end, which would make the pipe never
                # close -- must be closed, or the death of the host becomes
                # invisible.
                pass_fds=(read_fd,), close_fds=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                # Own session: a process-group kill aimed at the host must
                # not take down the thing that cleans up after it.
                start_new_session=True)
        except OSError:
            os.close(read_fd)
            os.close(write_fd)
            raise

        os.close(read_fd)       # only the watchdog holds this now

        # Close the previous write end before replacing it. A watchdog killed
        # externally (OOM, kill -9) leaves this Watchdog object alive with a
        # dead process and a still-open write end; restarting without closing
        # it leaks a descriptor per restart. Measured: five restarts grew the
        # process's fd count by five.
        if self._write_fd >= 0:
            try:
                os.close(self._write_fd)
            except OSError:
                pass

        self._write_fd = write_fd
        self._proc = proc

    def stop(self) -> None:
        """Stop the watchdog without killing anything.

        Closes the write end, which the watchdog reads as "host is gone" and
        responds to by killing the subtree -- so this is only safe after the
        subtree is already empty. Used by tests; normal operation never calls
        it, because the process exit is the signal.
        """
        with self._lock:
            if self._write_fd >= 0:
                try:
                    os.close(self._write_fd)
                except OSError:
                    pass
                self._write_fd = -1
            if self._proc is not None:
                try:
                    self._proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=5)
                self._proc = None

    @property
    def running(self) -> bool:
        return self._alive()

    @property
    def pid(self) -> int | None:
        return None if self._proc is None else self._proc.pid


#: One watchdog per subtree, keyed by the subtree path. A process that spawns
#: under three evaluation cgroups gets three watchdog processes, and the death
#: of the host signals all three through three independent pipes.
_watchdogs: dict[str, Watchdog] = {}
_watchdog_lock = threading.Lock()

#: parent -> subtree path, so repeated spawns under the same parent reuse the
#: same subtree rather than creating host-<token> anew (reusing the token also
#: keeps the name in cgroupfs stable for debugging).
_subtrees: dict[str, str] = {}

#: One token per process, shared by every subtree it creates. All of a host's
#: trees are then recognisable as the same host's, which is what makes
#: sweep_orphans able to reclaim them after a crash.
_token: str | None = None


def _process_token() -> str:
    global _token
    if _token is None:
        _token = uuid.uuid4().hex[:12]
    return _token


def ensure_subtree(parent: str) -> str:
    """The per-host subtree under `parent`, created on first use.

    One per (process, parent) pair. A caller that spawns under several
    evaluation cgroups gets several subtrees, one per cgroup.
    """
    from . import cgroup

    with _watchdog_lock:
        existing = _subtrees.get(parent)
        if existing is not None and os.path.isdir(existing):
            return existing
        path = cgroup.host_dir(parent, _process_token())
        _subtrees[parent] = path
        return path


def ensure(subtree: str) -> Watchdog:
    """Get the watchdog guarding `subtree`, starting it if needed.

    One process per subtree. The first call for a given subtree creates its
    watchdog; later calls only check that it is still alive and restart it if
    it died. Different subtrees get different watchdogs -- telling one
    watchdog about a second directory would leave that directory unguarded,
    which is the defect this shape exists to prevent.
    """
    with _watchdog_lock:
        wd = _watchdogs.get(subtree)
        if wd is None:
            wd = Watchdog(subtree)
            _watchdogs[subtree] = wd
        wd.ensure()
    return wd


def current() -> Watchdog | None:
    """The most recently used watchdog. For tests and for logging."""
    with _watchdog_lock:
        return next(reversed(_watchdogs.values()), None)


def all_watchdogs() -> list[Watchdog]:
    """Every watchdog this process has started. For tests and diagnostics."""
    with _watchdog_lock:
        return list(_watchdogs.values())


def reset_for_tests() -> None:
    """Drop every watchdog. Tests only."""
    global _token
    with _watchdog_lock:
        for wd in _watchdogs.values():
            wd.stop()
        _watchdogs.clear()
        _subtrees.clear()
        _token = None