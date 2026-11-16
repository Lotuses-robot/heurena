"""The uid pool: N accounts borrowed one at a time, one per running child.

Why this exists at all: two processes with the same uid can signal each
other, read each other's /proc/<pid>/environ, and -- measured -- kill(-1)
takes out every process that uid owns across the whole machine. With one
shared uid, any child could wipe out every other child on the box. The pool
confines that to processes that share a slot, which by construction is one.

The pool is an internal detail. spawn() takes no uid argument and callers
never learn which slot their child got.

Accounts are created lazily on first use (ensure_users), not at install
time: they are 32 entries in /etc/passwd, they cost nothing to create, and
requiring a separate setup step to exist would mean the very first spawn
fails on a fresh machine.

Lifetime is the process's: borrow() on spawn, release() on teardown. A pool
that is exhausted is a clean SpawnError, never a wait -- the caller should
know it asked for more concurrency than the machine is configured for.
"""

from __future__ import annotations

import os
import pwd
import subprocess
import threading

from .config import POOL_NAME_PREFIX, POOL_SIZE, POOL_UID_BASE, POOL_UID_MAX
from .errors import SetupError

#: Slots look like (name, uid, gid). One tuple per account.
Slot = tuple[str, int, int]


def slot_name(index: int) -> str:
    """unisolate-r00 ... unisolate-r31. Two digits is enough for the default 32."""
    return f"{POOL_NAME_PREFIX}{index:02d}"


def slot_uid(index: int) -> int:
    return POOL_UID_BASE + index


def all_slots() -> list[Slot]:
    """The full pool, in index order. Pure computation, touches nothing."""
    return [(slot_name(i), slot_uid(i), slot_uid(i)) for i in range(POOL_SIZE)]


# --- creating the accounts -------------------------------------------------


def ensure_users() -> list[str]:
    """Create any missing pool account. Idempotent; returns what it created.

    Each account gets a same-numbered group on purpose. `useradd --user-group`
    does NOT do this: measured, `useradd --uid 60001 --user-group` picks gid
    1000, because --user-group searches from GID_MIN and ignores the uid you
    gave it. A shared gid would leave the group half of the isolation open.

    An existing account whose uid or gid does not match the pool is a
    SetupError, not something quietly repaired: it means something else on
    this machine is using the range, and changing it would break that.
    """
    created: list[str] = []
    for name, uid, gid in all_slots():
        existing = _lookup(name)
        if existing is not None:
            _verify(existing, name, uid, gid)
            continue

        if _uid_in_use(uid):
            raise SetupError(
                f"uid {uid} is already taken by another account",
                hint=f"pick a free range: UNISOLATE_POOL_UID_BASE=<start>, or free uid {uid}",
            )

        _create(name, uid, gid)
        _verify(_lookup(name), name, uid, gid)
        created.append(name)
    return created


def _lookup(name: str) -> pwd.struct_passwd | None:
    try:
        return pwd.getpwnam(name)
    except KeyError:
        return None


def _verify(entry, name: str, uid: int, gid: int) -> None:
    if entry is None:
        raise SetupError(f"pool account {name} vanished while being created")
    if entry.pw_uid != uid or entry.pw_gid != gid:
        raise SetupError(
            f"pool account {name} has uid/gid {entry.pw_uid}/{entry.pw_gid}, "
            f"expected {uid}/{gid}",
            hint=f"another account is using this range; free it or set "
                 f"UNISOLATE_POOL_UID_BASE to a free block",
        )


def _uid_in_use(uid: int) -> bool:
    try:
        pwd.getpwuid(uid)
        return True
    except KeyError:
        return False


def _create(name: str, uid: int, gid: int) -> None:
    """Create the group then the account, both forced into the pool range.

    -K overrides UID_MIN/GID_MIN..MAX for this invocation only. Ubuntu's
    login.defs caps both at 60000, so without it useradd warns on every
    account (and, with --user-group, silently allocates the wrong gid).

    Tolerates a group that already exists. That case is reachable and it used
    to wedge the pool permanently: if groupadd succeeded and useradd then
    failed (disk full, an interrupted run, a name collision), every retry
    began with groupadd, which then failed with "group already exists" -- the
    account could never be created again by this code path. Checking the
    group first makes the operation resumable, which is the only useful
    property for a step that touches two separate databases.
    """
    if not _group_exists(name):
        _run(["groupadd", "--gid", str(gid),
              "-K", f"GID_MIN={gid}", "-K", f"GID_MAX={POOL_UID_MAX}", name])
    _run(["useradd",
          "--no-create-home",
          "--shell", "/usr/sbin/nologin",
          "--uid", str(uid),
          "--gid", str(gid),
          "-K", f"UID_MIN={uid}", "-K", f"UID_MAX={POOL_UID_MAX}",
          name])


def _group_exists(name: str) -> bool:
    try:
        import grp
        grp.getgrnam(name)
        return True
    except KeyError:
        return False


def _run(argv: list[str]) -> None:
    try:
        result = subprocess.run(argv, capture_output=True, text=True)
    except OSError as e:
        raise SetupError(f"cannot run {argv[0]}: {e}",
                         hint="install.sh needs useradd/groupadd (package passwd)") from e
    if result.returncode != 0:
        raise SetupError(
            f"{' '.join(argv)} failed: {result.stderr.strip()}",
            hint="unisolate needs root to create the uid pool",
        )


# --- borrowing -------------------------------------------------------------


class UidPool:
    """Hands out slots; returns them when the child is gone.

    Thread-safe because the supervisor thread and the caller both touch the
    pool through spawn/teardown paths. Contention is nil (one borrow per
    spawn), so a plain Lock is the right size of machinery.

    **Process-local.** Each process that imports unisolate gets its own free
    list, so two processes will both hand out slot 0. That is a real
    limitation and it is deliberate for v1: the pool tracks WHICH ACCOUNTS
    EXIST (a machine-wide fact, and ensure_users reconciles it safely) and
    WHICH ARE IN USE (a per-process fact). Making the second one machine-wide
    would need cross-process locking, and unisolate has exactly one consumer
    per host today: the sandbox daemon. If that ever stops being true, the
    place to fix it is here, not in the callers.

    Accounts left behind by a crashed process are handled separately: the
    cgroup tree outlives the process, so sweep_orphans finds and kills
    whatever is still running (架构设计.md §5.3).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._free: list[Slot] = []
        self._prepared = False

    def prepare(self) -> list[str]:
        """Create accounts and reset the free list. Safe to call repeatedly.

        The first call does the work; later calls are no-ops, so spawn can
        call it unconditionally without a "have we initialised yet" flag
        leaking into every call site.
        """
        with self._lock:
            if self._prepared:
                return []
            created = ensure_users()
            self._free = all_slots()
            self._prepared = True
            return created

    def borrow(self) -> Slot:
        with self._lock:
            if not self._prepared:
                raise RuntimeError("UidPool.prepare() must run before borrow()")
            if not self._free:
                raise _exhausted()
            return self._free.pop(0)

    def release(self, slot: Slot) -> None:
        """Return a slot, keeping the free list in uid order.

        Sorted rather than appended: with the list ordered, a spawn/release
        cycle hands out the lowest free uid every time, so the same sequence
        of operations produces the same uids in the logs. Appending to the
        tail would rotate through all 32 slots and make two runs of the same
        test disagree about who was who, for no benefit -- the slots are
        interchangeable, so the cheapest reproducible order is the right one.
        """
        with self._lock:
            if slot in self._free:
                return
            self._free.append(slot)
            self._free.sort(key=lambda s: s[1])

    @property
    def available(self) -> int:
        with self._lock:
            return len(self._free)


def _exhausted():
    from .errors import SpawnError

    return SpawnError(
        "no_free_uid",
        f"all {POOL_SIZE} pool slots are in use; raise UNISOLATE_POOL_SIZE "
        f"or reduce concurrency",
    )
