"""The host side of the watchdog: one per process, started on first spawn.

Companion to watchdog.py. This file owns the write end, and the ownership is
the entire mechanism: the fd lives in the process fd table, so it survives
any single thread exiting and closes only when the whole process is gone.

Two things this deliberately is not:

  Not per spawn. One watchdog guards one subtree, and the subtree covers
  every child this process starts. A second watchdog would mean a second
  process for no gain, and a per-child watchdog would multiply the cost by
  the number of children.

  Not authoritative. If the watchdog itself dies -- OOM, an external kill --
  the guarantee weakens to "cleaned up on the next start" via sweep_orphans.
  So spawn() polls it and restarts it, which costs a getppid-style check per
  spawn and nothing else.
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
    """Owns the write end of the death pipe and the watchdog process.

    Started lazily by spawn(). The write end is never closed explicitly:
    closing it would look exactly like the host dying, and the watchdog would
    kill a subtree that is about to be cleaned up properly anyway. The
    process exiting closes it, which is the signal we want -- so atexit is
    used only to reap the child, not to signal it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._write_fd = -1
        self.token = uuid.uuid4().hex[:12]
        self.subtree: str | None = None

    # --- lifetime ---------------------------------------------------------

    def ensure(self, subtree: str) -> None:
        """Start the watchdog for `subtree` if it is not already running.

        Idempotent, and cheap when already running: one poll(). Called from
        every spawn because a watchdog that died between spawns would
        otherwise leave the next child unprotected, and nothing else would
        notice.
        """
        with self._lock:
            if self._alive():
                return
            self._start(subtree)

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _start(self, subtree: str) -> None:
        read_fd, write_fd = os.pipe()

        try:
            proc = subprocess.Popen(
                [sys.executable, "-S", "-B", WATCHDOG_PATH, subtree, str(read_fd)],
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
        self._write_fd = write_fd
        self._proc = proc
        self.subtree = subtree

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


#: One per process. Created on first use, never replaced.
_watchdog: Watchdog | None = None
_watchdog_lock = threading.Lock()

#: parent -> subtree path, so repeated spawns under the same parent reuse the
#: same subtree rather than creating host-<token> anew (and reusing the token
#: keeps the name in cgroupfs stable for debugging).
_subtrees: dict[str, str] = {}


def ensure_subtree(parent: str) -> str:
    """The per-host subtree under `parent`, created on first use.

    One per (process, parent) pair. A caller that switches parents gets a
    second subtree -- which is correct: the watchdog kills what it was told
    to guard, and it was told about one subtree.
    """
    global _watchdog
    from . import cgroup

    with _watchdog_lock:
        if _watchdog is None:
            _watchdog = Watchdog()
        existing = _subtrees.get(parent)
        if existing is not None and os.path.isdir(existing):
            return existing
        path = cgroup.host_dir(parent, _watchdog.token)
        _subtrees[parent] = path
        return path


def ensure(subtree: str) -> Watchdog:
    """Get the process's watchdog, starting it if needed."""
    global _watchdog
    with _watchdog_lock:
        if _watchdog is None:
            _watchdog = Watchdog()
        _watchdog.ensure(subtree)
    return _watchdog


def current() -> Watchdog | None:
    return _watchdog


def reset_for_tests() -> None:
    """Drop the process-wide watchdog. Tests only."""
    global _watchdog
    with _watchdog_lock:
        if _watchdog is not None:
            _watchdog.stop()
        _watchdog = None
        _subtrees.clear()