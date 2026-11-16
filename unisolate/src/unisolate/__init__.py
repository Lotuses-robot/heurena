"""unisolate -- run untrusted code in a cage and report the facts.

Give it code and limits, it gives you back how the process ended and what it
used. It does not know what the code is for, whether it won, or what a good
score is; those are the caller's business.

    from unisolate import spawn

    h = spawn(
        files={"main.py": "print('hi')"},
        command=["python3", "-u", "-I", "main.py"],
        limits={"wallMs": 10_000, "memMb": 256},
    )
    h.wait()
    print(h.facts().status, h.facts().cpu_ms)

Requires root and Linux with cgroup v2. Run `unisolate-check` to see whether
this host can do it.
"""

__version__ = "0.1.0"

from .config import CGROUP_ROOT, POOL_SIZE, WORK_DIR  # noqa: F401  (re-exported)
from .errors import ChildGone, SetupError, SpawnError, UnisolateError  # noqa: F401
from .uidpool import UidPool  # noqa: F401

#: Process-wide pool. One instance per process, because the pool is a
#: property of the machine (which accounts exist and which are in use), not
#: of any one caller. spawn() borrows from it and releases on teardown.
pool = UidPool()


def prepare() -> list[str]:
    """Make the host ready: uid pool, work dir, cgroup root. Idempotent.

    Called lazily by spawn on first use; exposed here so a caller can pay the
    cost up front (about 100 ms for 32 accounts) instead of on the first
    spawn. Importing the package does NOT call this -- an import should not
    require root or touch the filesystem.
    """
    import os

    from . import cgroup

    created = pool.prepare()

    if not os.path.isdir(WORK_DIR):
        os.makedirs(WORK_DIR, mode=0o755, exist_ok=True)

    cgroup.ensure_root()
    cgroup.sweep_orphans()
    return created


def spawn(*args, **kwargs):
    """Not implemented until S5.

    The signature, once it lands, is:

        spawn(files: dict[str, str], command: list[str], limits: dict) -> Handle

    Importing the name early keeps `from unisolate import spawn` stable while
    the pieces behind it are built.
    """
    raise NotImplementedError("spawn lands in S5; S1 installs the package and its six-step shim")


__all__ = [
    "__version__",
    "spawn",
    "prepare",
    "pool",
    "UnisolateError",
    "SetupError",
    "SpawnError",
    "ChildGone",
    "CGROUP_ROOT",
    "WORK_DIR",
    "POOL_SIZE",
]
