"""Exceptions unisolate raises.

Three groups, because the caller handles them differently:

    UnisolateError
    ├── SetupError      the machine is not in a state unisolate can work in
    ├── SpawnError      this particular spawn failed, the machine is fine
    └── ChildGone       the child died while you were talking to it

The split matters: SetupError means "fix the host" and retrying is pointless.
SpawnError means "this one failed" and the next one may well succeed.
ChildGone is not an error condition at all in the usual sense -- it is the
child ending, reported at the moment the caller tried to use a dead pipe.
"""

from __future__ import annotations


class UnisolateError(Exception):
    """Base for everything unisolate raises."""


class SetupError(UnisolateError):
    """The host cannot run unisolate as configured.

    Raised for things the caller may be able to fix but a retry will not:
    not root, no cgroup v2, a uid pool entry with the wrong gid, a package
    installed on a 9p mount. `check` holds the same conditions as booleans.

    Has a `hint` because every one of these has a specific remedy and a bare
    traceback would waste the reader's time.
    """

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint

    def __str__(self) -> str:
        return f"{super().__str__()}\n  hint: {self.hint}" if self.hint else super().__str__()


class SpawnError(UnisolateError):
    """This spawn could not be carried out.

    `reason` is a short machine-readable tag so callers can branch without
    parsing prose. Current values:

        no_free_uid     the pool is exhausted (POOL_SIZE concurrent children)
        setup_failed    the shim died during the six steps; `detail` says which
        cgroup_exists   a leaf with this name is already present
        cgroup_io       cgroupfs refused a write (permissions, missing file)
    """

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


class ChildGone(UnisolateError):
    """The child is no longer there.

    Raised by write() when the pipe has no reader left. This is the expected
    way to learn a child died mid-conversation, not an internal fault -- the
    child's own fate comes from wait(), not from this exception.
    """