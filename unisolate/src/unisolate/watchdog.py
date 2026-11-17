#!/usr/bin/env python3
"""Death-pipe watchdog: when the host process dies, kill its children.

unisolate is a library, so "the process that enforces the limits" is the
caller's process. If that process dies -- SIGKILL, a crash, the OOM killer,
the user closing the laptop -- nothing is left to run cgroup.kill. The
cgroups outlive it (they are in a tmpfs, not in its address space) and so do
the children.

What survives a dead host, and what does not:

    memory.max   keeps working -- the kernel enforces it
    pids.max     keeps working -- the kernel enforces it
    cpuMs        stops working -- it was a polling loop in the host
    wallMs       stops working -- it was a deadline in the host

So a child spinning in a loop outlives its host and burns a core forever.
That is the failure this file exists to prevent.

    host process  ──write end──► (pipe) ──read end──► this process
                   starts us once, keeps the write end open

    host dies  →  its fd table goes  →  read returns 0  →  kill  →  exit

Why a pipe and not PR_SET_PDEATHSIG: PDEATHSIG fires when the parent THREAD
dies, not the parent process. A caller spawning from a thread-pool worker
would get its children killed the moment that worker returned, which is
worse than not killing at all. A pipe read end is owned by the process's fd
table, so a single thread exiting changes nothing -- only the whole process
disappearing closes the write end.

Usage (by api.py, not by callers):

    watchdog.py <cgroup_dir_to_kill> <read_fd>

The read fd is passed, not assumed: os.pipe() hands out whatever numbers are
free, and dup2-ing over arbitrary fds in a multithreaded process is how you
close something important.
"""

from __future__ import annotations

import errno
import os
import select
import sys

#: How often the watchdog checks whether its subtree still exists.
#:
#: The death pipe is the primary signal, but it only fires when the HOST
#: exits -- and a sandbox host runs for days. Between evaluations the host
#: deletes each finished evaluation's tree, so without this check the
#: watchdog for that tree sits on a pipe forever: one process and about
#: 9.4 MB per evaluation. Measured: ten finished evaluations left ten
#: watchdogs and 96 MB resident.
#:
#: One second is a compromise -- fast enough that a finished evaluation's
#: watchdog is long gone before anyone counts processes, slow enough that a
#: stat() per second costs nothing. Idle CPU stays at zero because select()
#: sleeps for the interval rather than spinning.
SUBTREE_POLL_S = 1.0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        sys.stderr.write("usage: watchdog.py <cgroup_dir> <read_fd>\n")
        return 2

    cgroup_dir = argv[0]
    try:
        read_fd = int(argv[1])
    except ValueError:
        sys.stderr.write(f"watchdog: bad fd {argv[1]!r}\n")
        return 2

    # Own session: a process-group kill aimed at the host must not take the
    # watchdog down with it, because the watchdog is what cleans up after it.
    try:
        os.setsid()
    except OSError:
        pass

    if not _watch(read_fd, cgroup_dir):
        return 0                     # host closed the pipe, or the tree is gone

    _kill(cgroup_dir)
    return 0


def _watch(read_fd: int, cgroup_dir: str) -> bool:
    """Wait for the host to die OR for the subtree to be removed.

    True means the host is gone and the children must be killed. False means
    the subtree disappeared first: the host finished this evaluation and
    cleaned up properly, so there is nothing left to guard and this process
    should exit.

    Two signals race, and either one ending the wait is correct:

      the pipe closes   the host process vanished; its children are orphans
      the subtree goes  this evaluation is over; the host deleted the tree

    Without the second, a long-lived host accumulates one watchdog per
    evaluation it ever ran -- measured at 9.4 MB each, unbounded, on a
    machine meant to stay up.

    A read of 0 bytes on the pipe means every writer has closed. The host's
    write end is the only one (children must not inherit it -- see api.py),
    so 0 means the host's whole fd table is gone. Bytes are not part of the
    protocol; anything arriving is ignored rather than acted on, because
    exiting on a stray write would leave children unkilled.
    """
    while True:
        try:
            ready, _, _ = select.select([read_fd], [], [], SUBTREE_POLL_S)
        except OSError as e:
            if e.errno == errno.EINTR:
                continue
            return False             # fd closed under us; nothing to do
        except ValueError:
            return False             # fd already closed

        if ready:
            try:
                chunk = os.read(read_fd, 4096)
            except OSError as e:
                if e.errno == errno.EINTR:
                    continue
                return False
            if not chunk:
                return True          # every writer gone: the host died

        if not os.path.isdir(cgroup_dir):
            return False             # evaluated, cleaned up, nothing to guard


def _kill(cgroup_dir: str) -> None:
    """Kill everything under `cgroup_dir`, then remove what can be removed.

    Recursive by definition: cgroup.kill takes the cgroup and every
    descendant. No pid enumeration, so a child forking during the kill still
    dies, and a child spawned a microsecond before the host died is covered.

    Also removes the leftovers. An empty cgroup is harmless but it is one
    more thing sweep_orphans has to notice on the next start, and the whole
    point of this process is that the next start should find nothing to do.
    Removal is bottom-up because a cgroup with children in it cannot be
    removed. Best effort throughout: if something is already gone, fine.
    """
    path = os.path.join(cgroup_dir, "cgroup.kill")
    try:
        with open(path, "w") as f:
            f.write("1")
    except OSError:
        return

    # Wait for the subtree to empty so removal does not race the kernel.
    import time

    for _ in range(200):            # 2 s at 10 ms
        if _empty(cgroup_dir):
            break
        time.sleep(0.01)

    _remove_tree(cgroup_dir)


def _empty(cgroup_dir: str) -> bool:
    """True when nothing is left anywhere in this subtree."""
    try:
        with open(os.path.join(cgroup_dir, "cgroup.procs")) as f:
            if f.read().strip():
                return False
    except OSError:
        return True                 # already gone
    try:
        children = os.listdir(cgroup_dir)
    except OSError:
        return True
    return all(_empty(os.path.join(cgroup_dir, c)) for c in children
               if not os.path.isfile(os.path.join(cgroup_dir, c)))


def _remove_tree(cgroup_dir: str) -> None:
    """Remove a subtree bottom-up. Silently gives up on anything stubborn."""
    try:
        names = os.listdir(cgroup_dir)
    except OSError:
        return
    for name in names:
        sub = os.path.join(cgroup_dir, name)
        if os.path.isdir(sub):
            _remove_tree(sub)
    try:
        os.rmdir(cgroup_dir)
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))