"""cgroup v2 plumbing: create the tree, set limits, kill, read usage.

Two facts drive almost every line here, both measured (Step0-实测报告.md):

1. **A cgroup whose subtree_control is non-empty cannot hold processes.**
   Writing a pid into it gives EBUSY. So controllers are enabled on the
   ANCESTORS and the leaf is left bare -- backwards from what "set up the
   limits on the leaf" suggests.

2. **cgroup.kill is recursive.** One write takes out the process and every
   descendant, including ones that double-forked and called setsid. That is
   what makes "kill the whole tree" a single syscall instead of a walk.

Creating and removing a cgroup costs about 0.02 ms, so nothing here is
pooled or reused: every spawn gets a fresh leaf, every teardown removes it.
"""

from __future__ import annotations

import os
import time

from .config import CGROUP_ROOT
from .errors import SetupError, SpawnError

# Controllers unisolate needs. cpu for time accounting, memory for the cap,
# pids for fork bombs.
CONTROLLERS = ("cpu", "memory", "pids")


def _write(path: str, value: str) -> None:
    with open(path, "w") as f:
        f.write(value)


def _read(path: str) -> str:
    """Read a cgroupfs file, without its trailing newline.

    Every one of these files ends in a newline, and comparing '8\\n' against
    '8' is a bug waiting to happen in every caller. Normalising here means
    callers compare values, not formatting.
    """
    with open(path) as f:
        return f.read().strip()


# --- the root --------------------------------------------------------------


def ensure_root(root: str = CGROUP_ROOT) -> None:
    """Create unisolate's cgroup root and enable controllers beneath it.

    Idempotent, and cheap enough to call on every spawn. Needed because
    /sys/fs/cgroup is a tmpfs: it does not survive a reboot, so a root that
    existed last session is simply gone this session.

    Enables controllers in THREE places, and all three are needed:

      grandparent  so the root itself has cpu.stat / memory.max to read
      root         so leaves created under it get the whole set
      (leaf        deliberately NONE -- see create_leaf)

    Skipping the root's own subtree_control is the subtle one: leaves still
    appear to work, because a controller enabled higher up leaks a few files
    into the child cgroup, but memory.max and pids.max are missing and the
    limits enforced are not the ones you configured.
    """
    parent = os.path.dirname(root.rstrip("/"))
    try:
        os.makedirs(root, exist_ok=True)
    except OSError as e:
        raise SetupError(
            f"cannot create cgroup root {root!r}: {e}",
            hint="unisolate needs root and a mounted cgroup2 filesystem",
        ) from e

    _enable_controllers(parent)
    _enable_controllers(root)


def _enable_controllers(path: str) -> None:
    """Turn on cpu/memory/pids in `path`'s subtree_control.

    Writing is additive and idempotent: '+cpu' on a file that already lists
    cpu does nothing.

    Raises rather than passing silently. An earlier version swallowed the
    error, betting that "the controllers are surely enabled already"; the bet
    fails on a freshly created root, and the failure is invisible -- leaves
    are created, spawns succeed, and memory.max is simply absent. Loud here,
    with the exact write that failed, is the only version that is debuggable.
    """
    ctl = os.path.join(path, "cgroup.subtree_control")
    try:
        _write(ctl, "+" + " +".join(CONTROLLERS))
    except OSError as e:
        raise SetupError(
            f"cannot enable {', '.join(CONTROLLERS)} in {ctl}: {e}",
            hint=f"the kernel must offer these controllers and {path} must not "
                 f"have processes of its own (that is what EBUSY means)",
        ) from e


# --- leaves ----------------------------------------------------------------


def create_group(path: str) -> str:
    """Make `path` a cgroup that can hold child cgroups with live limits.

    For callers who want to own a tree of their own -- one cgroup per
    evaluation, with a memory budget written on it and players underneath.
    Creating the directory is not enough: a cgroup only gains its controller
    files when its parent delegates them, so a plain mkdir produces a
    directory whose memory.max does not exist and whose children inherit
    nothing. That failure is silent until someone tries to write a limit.

    Idempotent, and safe on a path that already exists.

    Note the asymmetry with create_leaf, and it is not cosmetic: a GROUP
    enables controllers so its children get them, a LEAF must not have any or
    it cannot hold processes (EBUSY on cgroup.procs). This function is for the
    middle of a tree. Do not use it on the cgroup that will hold a child.
    """
    os.makedirs(path, exist_ok=True)
    _enable_chain(path)
    _enable_controllers(path)
    return path


def set_budget(group: str, mem_mb: int) -> None:
    """Set a memory budget on a group, swap included.

    Two writes, not one, and the second is the one people forget:

        memory.max       the budget
        memory.swap.max  zero

    Without disabling swap, a child can exceed `memory.max` by swapping and
    never trip the OOM killer. Measured on this machine with a 96 MiB budget
    and a child asking for 300 MiB: without swap.max=0 the child finished
    normally with `oom_kill 0`; with it, the kernel killed it at ~90 MiB.

    So the limit looked enforced and was not -- the worst kind of limit. This
    function exists so a caller setting a per-evaluation budget writes one
    call instead of two lines it has to remember.

    The same pairing is applied to every child's own leaf by apply_limits();
    this is the parent-cgroup equivalent for callers building their own tree.
    """
    _write_checked(os.path.join(group, "memory.max"), f"{mem_mb}M")
    try:
        _write(os.path.join(group, "memory.swap.max"), "0")
    except OSError:
        # A kernel without swap accounting cannot swap, so there is nothing
        # to disable. Fine.
        pass


def create_leaf(parent: str, name: str) -> str:
    """Create `<parent>/<name>` as a limit-bearing leaf and return its path.

    Three steps, in this order, and each is load-bearing:

      1. enable controllers on every ANCESTOR of parent, outermost first --
         a cgroup only HAS a cgroup.subtree_control file if its own parent
         enabled controllers, so a caller who made their own tree with mkdir
         gets a parent that cannot delegate anything. Fixing the chain is
         this function's job: a caller should not have to know that creating
         a directory in cgroupfs is not enough.
      2. enable controllers on `parent` itself -- the LEAF must not have any,
         or it cannot hold the child (EBUSY on cgroup.procs)
      3. mkdir the leaf

    Raises SpawnError(cgroup_exists) rather than reusing a name: a leftover
    leaf means a leftover process, and silently adopting it would hand the
    new child someone else's limits and someone else's CPU accounting.
    """
    leaf = os.path.join(parent, name)
    if os.path.exists(leaf):
        raise SpawnError("cgroup_exists", leaf)

    _enable_chain(parent)
    _enable_controllers(parent)

    try:
        os.makedirs(leaf)
    except OSError as e:
        raise SpawnError("cgroup_io", f"mkdir {leaf}: {e}") from e

    # Verify the leaf actually got its limit files. A leaf under a parent
    # with no controllers looks fine and enforces nothing, which is worse
    # than failing loudly.
    missing = [f for f in ("cpu.stat", "memory.max", "pids.max") if not os.path.exists(os.path.join(leaf, f))]
    if missing:
        remove(leaf)
        raise SetupError(
            f"cgroup leaf {leaf!r} has no {', '.join(missing)}",
            hint=f"enable controllers on {parent!r} first: echo '+cpu +memory +pids' > {parent}/cgroup.subtree_control",
        )
    return leaf


def _enable_chain(path: str) -> None:
    """Enable controllers on every ancestor of `path`, outermost first.

    cgroupfs propagates controllers downward only one level at a time: a
    directory gains its controller files when its PARENT writes them into
    subtree_control, and passes them on only if it writes them itself. So a
    four-level tree needs the switch flipped at four levels, in order, or the
    bottom levels simply do not have the files.

    Cheap and idempotent -- writing '+cpu' to a cgroup that already lists cpu
    does nothing -- so this runs on every leaf creation rather than tracking
    what has been done already.

    Bounded at the mount point: /sys/fs/cgroup always has processes, and
    `/` is not a cgroup. Walking up until the path stops changing avoids
    depending on a hardcoded depth.
    """
    ancestors = []
    cur = os.path.dirname(path.rstrip("/"))
    while cur and cur != "/" and os.path.isdir(cur):
        if not os.path.exists(os.path.join(cur, "cgroup.controllers")):
            break                      # not inside cgroupfs any more
        ancestors.append(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent

    for ancestor in reversed(ancestors):
        _enable_controllers(ancestor)


def remove_tree(path: str) -> bool:
    """Kill everything under `path`, then remove it and all its descendants.

    The teardown a caller needs when it owns a whole tree: remove() only
    handles one empty directory, and a caller-created group with host
    subtrees inside cannot be removed without walking down first.

    Returns True when the path is gone.
    """
    if not os.path.isdir(path):
        return True

    kill(path)                      # recursive by definition
    try:
        children = os.listdir(path)
    except OSError:
        return False
    for name in children:
        sub = os.path.join(path, name)
        if os.path.isdir(sub):
            remove_tree(sub)
    return remove(path)


def remove(leaf: str) -> bool:
    """Remove a leaf, returning whether it is gone.

    Does not raise: every call site is teardown, where an exception would
    mask the real failure. But it reports, because a leaf left behind is a
    real condition the caller may want to surface rather than assume away.

    A populated cgroup cannot be removed (EBUSY). kill() waits for emptiness
    by default so the usual sequence works; if this still fails, something is
    still alive in there.
    """
    try:
        os.rmdir(leaf)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


# --- limits ----------------------------------------------------------------


def apply_limits(leaf: str, *, mem_mb: int | None, proc_limit: int | None) -> None:
    """Write the limits cgroupfs can enforce: memory and process count.

    Deliberately takes no CPU limit. `cpu.max` is a RATE quota (50% of a core)
    and `cpu.weight` is a share, so neither expresses "after N milliseconds of
    CPU, stop" -- that is a cumulative budget, and cgroupfs has no knob for it.
    The supervisor polls cpu.stat and kills instead (架构设计.md §4.3). Passing
    a cpu_ms argument here would suggest otherwise, so there is none.

    Deliberately does not touch memory.oom.group either. Its default (0) kills
    the process that went over, which is the honest primitive: unisolate reports
    what happened, and whether the caller wants to abort the whole evaluation in
    response is the caller's policy. A budget that a child can blow is a
    budgeting mistake one layer up, not something this layer should paper over.

    Both parameters accept None, meaning "do not constrain", so this can also
    be used to inspect a leaf without changing it.
    """
    if mem_mb is not None:
        set_budget(leaf, mem_mb)

    if proc_limit is not None:
        _write_checked(os.path.join(leaf, "pids.max"), str(proc_limit))


def _write_checked(path: str, value: str) -> None:
    try:
        _write(path, value)
    except OSError as e:
        raise SpawnError("cgroup_io", f"write {path}={value!r}: {e}") from e


# --- reading usage ---------------------------------------------------------


def read_cpu_usec(leaf: str) -> int | None:
    """Cumulative CPU time in microseconds, or None if unreadable.

    Accurate at every point, including just after exit: measured spread was
    0.00 ms over 600 ms of sampling, so there is no rstat lag to wait out.
    The only systematic error is CPU burned BEFORE the process joined this
    cgroup, which the shim avoids by joining before exec (Step0 report §7).
    """
    try:
        for line in _read(os.path.join(leaf, "cpu.stat")).splitlines():
            if line.startswith("usage_usec"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def read_mem_peak_kb(leaf: str) -> int | None:
    """Peak memory in KiB.

    memory.peak exists on kernel 5.19+; measured present here on 6.18.
    Falls back to memory.current, which understates the peak but is better
    than reporting nothing.
    """
    for name in ("memory.peak", "memory.current"):
        try:
            return int(_read(os.path.join(leaf, name))) // 1024
        except (OSError, ValueError):
            continue
    return None


def oom_killed(leaf: str) -> bool:
    """Whether the kernel OOM-killed anything in this cgroup.

    This is the only way to tell "the child hit memory.max" from "the child
    was sent SIGKILL for some other reason": both arrive as signal 9, and by
    the time we look, the usage numbers are already gone.
    """
    try:
        for line in _read(os.path.join(leaf, "memory.events")).splitlines():
            key, _, value = line.partition(" ")
            if key == "oom_kill":
                return int(value) > 0
    except (OSError, ValueError):
        pass
    return False


# --- killing ---------------------------------------------------------------


def kill(leaf: str, *, wait: bool = True, timeout_s: float = 2.0) -> bool:
    """Kill every process in this cgroup and all its descendants.

    One recursive write, no pid enumeration, so a child that forks during
    the kill still dies. Verified against a double-fork + setsid escapee
    (Step0 report §3). Falls back to signalling the listed pids on kernels
    older than 5.14, where cgroup.kill does not exist.

    **The write is not synchronous.** Measured: cgroup.procs is still
    populated immediately after the write and empties within ~50 ms. That
    matters because rmdir on a populated cgroup fails with EBUSY, and
    teardown would then leave the leaf behind. With wait=True (the default)
    this blocks until the cgroup is empty or the timeout expires.

    Returns True if the cgroup is empty afterwards. Callers that cannot
    afford to block can pass wait=False and poll cgroup.procs themselves --
    the spawn path does exactly that, since it has a supervisor thread that
    would otherwise be blocked here.
    """
    kill_path = os.path.join(leaf, "cgroup.kill")
    wrote = True
    try:
        _write(kill_path, "1")
    except OSError:
        wrote = False
        import signal

        for pid in procs(leaf):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    if not wait:
        return not procs(leaf)

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not procs(leaf):
            return True
        time.sleep(0.01)
    return not procs(leaf)


def procs(leaf: str) -> list[int]:
    """Pids currently in this cgroup. Descendants are included by the kernel."""
    try:
        return [int(p) for p in _read(os.path.join(leaf, "cgroup.procs")).split()]
    except (OSError, ValueError):
        return []


# --- orphan recovery -------------------------------------------------------

#: Leaf names unisolate creates. Anything else under a host dir was put there
#: by someone else and must not be swept up.
LEAF_PREFIX = "child-"

#: Per-host-process subtree. Children live at <parent>/host-<token>/child-*.
#: The token makes a host's tree distinguishable from every other host's, which
#: is what lets the watchdog kill "this host's children" without touching the
#: parent itself -- the parent may be a caller's evaluation cgroup holding a
#: memory budget, or a shared root with other processes' trees in it.
HOST_PREFIX = "host-"


def host_dir(parent: str, token: str) -> str:
    """The subtree this host process owns under `parent`. Created if absent.

    A group, not a leaf: it holds child cgroups, so it must delegate
    controllers (see create_group).
    """
    return create_group(os.path.join(parent, HOST_PREFIX + token))


def sweep_orphans(root: str = CGROUP_ROOT) -> list[str]:
    """Kill and remove every leftover leaf under `root`.

    The cgroup tree outlives the process that made it (it lives in a tmpfs,
    not in our memory), so a crashed caller leaves leaves behind -- with
    children still running and, crucially, with no supervisor to enforce
    their CPU deadline. Called once when unisolate first touches the tree.

    Recurses into host-* subtrees so that a two-level layout is swept too.
    Only names starting with LEAF_PREFIX or HOST_PREFIX are touched. Returns
    the leaves that were killed AND removed -- a leaf that refuses to be
    removed (something still alive in it) is left off the list, so the caller
    can tell the difference between "cleaned" and "tried".
    """
    swept: list[str] = []
    try:
        names = os.listdir(root)
    except OSError:
        return swept

    for name in names:
        path = os.path.join(root, name)
        if not os.path.isdir(path):
            continue

        if name.startswith(HOST_PREFIX):
            swept.extend(sweep_orphans(path))     # leaves inside first
            kill(path)
            if remove(path):
                swept.append(path)
        elif name.startswith(LEAF_PREFIX):
            kill(path)
            if remove(path):
                swept.append(path)
    return swept
