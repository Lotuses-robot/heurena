"""Constants unisolate depends on, split by whether you are allowed to change them.

Two groups, and the split is the point:

    Deployment settings   where things live, how big the pool is. Real
                          configuration -- someone installing this elsewhere
                          may need different values. Overridable via the
                          UNISOLATE_* environment variables read below.

    Facts                 kernel ABI numbers, protocol field ids, and the
                          security policy (what gets masked, what env the
                          child sees). Not knobs. Each came from measurement
                          (docs/Step0-实测报告.md) or from a limit found by
                          trying; changing one silently breaks a guarantee.

The child's environment is deliberately NOT taken from here at runtime --
see FIXED_ENV. Only unisolate's own process reads these variables, and the
child gets exactly the whitelist, never the ambient environment.
"""

import os


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from None


# --- deployment settings ---------------------------------------------------

#: Mount point for the private per-child tmpfs. The shim mounts a fresh
#: tmpfs here inside each child's private mount namespace, so the name is
#: global but its CONTENTS are per-child. Must pre-exist, because you cannot
#: mount onto a path that is not there; spawn creates it lazily.
WORK_DIR = _env("UNISOLATE_WORK_DIR", "/work")

#: Default parent of every child cgroup. spawn() also accepts an explicit
#: cgroupParent, so callers that own a larger tree can nest under it. This is
#: the fallback for callers that do not care.
CGROUP_ROOT = _env("UNISOLATE_CGROUP_ROOT", "/sys/fs/cgroup/unisolate")

#: 16 = 8 concurrent games of two players each, the expected working set,
#: with room for one evaluation to be mid-teardown while its replacement
#: starts. Running out is a clean SpawnError, not a hang.
#:
#: Was 32, sized for 4 evaluations x 8 children. Lowered because that ceiling
#: was never reachable in practice -- a turn-based game is two children, not
#: eight -- and every slot costs a real account, a real uid, and a supervisor
#: thread polling cpu.stat at 100 Hz. Measured: 32 slots idle-polling is
#: 2.45% of one core; 16 is half that.
POOL_SIZE = _env_int("UNISOLATE_POOL_SIZE", 16)
if POOL_SIZE < 1:
    raise ValueError(
        f"UNISOLATE_POOL_SIZE must be at least 1, got {POOL_SIZE}. "
        f"A pool of zero is not a smaller pool -- it is one that can never "
        f"serve a spawn, and the failure would surface as no_free_uid on the "
        f"first call rather than as the configuration error it is.")

#: Starts above Ubuntu's UID_MAX=60000 so useradd never allocates here by
#: accident, and stays below systemd's DynamicUser range (61184+).
POOL_UID_BASE = _env_int("UNISOLATE_POOL_UID_BASE", 60001)

#: usernames are "<PREFIX><NN>", zero-padded to two digits. Two digits covers
#: the default pool; a larger pool produces names that sort lexically out of
#: order (r99 before r100), which is untidy but not wrong -- nothing parses
#: them. Raising the pool past 100 is a deployment choice, not a code change.
POOL_NAME_PREFIX = _env("UNISOLATE_POOL_PREFIX", "unisolate-r")

#: The pool occupies exactly [BASE, BASE + SIZE - 1]. Derived, not configured:
#: a pool is a contiguous block by definition, and two independent knobs would
#: only create a way to describe an impossible pool.
POOL_UID_MIN = POOL_UID_BASE
POOL_UID_MAX = POOL_UID_BASE + POOL_SIZE - 1

#: The shim sits next to this module, wherever install.sh put the package.
#: Derived from __file__ rather than configured: a path that must agree with
#: an install-time decision should not have a second, divergent source.
#:
#: The install location MUST be a native Linux filesystem, never /mnt/*.
#: Measured 22 ms from /usr/local vs 89 ms from /mnt (9p), paid on every
#: spawn. See 架构设计.md §3.6. (The SOURCE tree may live on /mnt; only the
#: installed copy matters.)
SHIM_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shim.py")


# --- facts: kernel ABI -----------------------------------------------------

#: How often the supervisor re-reads cpu.stat. Measured overshoot is 8-13 ms
#: regardless of the limit, dominated by this interval, not by rstat lag
#: (there is none -- spread was 0.00 ms over 600 ms). Step0 report §6, §7.
POLL_INTERVAL_MS = 10

#: Namespaces unshared in the child. All three verified working on this
#: kernel (Step0 report §4). NEWIPC matters even though /dev/shm is masked:
#: SysV shm/sem/msg live in the kernel keyed by integer, not in the filesystem.
CLONE_NEWNS = 0x00020000
CLONE_NEWNET = 0x40000000
CLONE_NEWIPC = 0x08000000

MSG_RECURSIVE = 16384      # MS_REC
MSG_PRIVATE = 1 << 18      # MS_PRIVATE
MSG_NOSUID = 2
MSG_NODEV = 4


# --- facts: shim protocol --------------------------------------------------
#
# The shim's argv is positional and fixed:
#
#     shim.py <spec_fd> <error_fd> <uid> <gid> <cgroup_dir> -- <command...>
#
# The fd numbers are passed rather than assumed, because os.pipe() hands out
# whatever numbers happen to be free and the caller must not dup2 over
# arbitrary fds in a multithreaded process.
#
# The spec goes through a pipe, not argv: /proc/<pid>/cmdline is world-
# readable, so passing the code as an argument would publish it to every
# process on the machine.

#: Exit status meaning "setup failed; see error_fd for which step".
EXIT_SETUP_FAILED = 90

#: How long teardown waits for a killed child to actually disappear. A
#: SIGKILL is immediate but reaping is not, and a teardown that blocks
#: forever holds the whole spawn's cleanup hostage.
REAP_TIMEOUT_S = 5.0


# --- facts: security policy ------------------------------------------------
#
# These decide what the child can see and reach. They are policy, not
# configuration: loosening one is a different product, not a deployment.

#: Directories replaced by an empty tmpfs inside the child's mount namespace.
#: Masking is not sealing: each becomes a fresh writable tmpfs, so /tmp still
#: works but no longer shares state with the host or with other children.
MASK_DIRS = ("/mnt", "/root", "/home", "/tmp", "/dev/shm")

#: PATH is fixed, never inherited. Inheriting would hand the child whatever
#: the caller happens to have, including any directory the caller can write.
FIXED_PATH = "/usr/local/bin:/usr/bin:/bin"

#: The child's environment is this whitelist and nothing else. Inheriting
#: would leak caller state (a socket path, a token) straight into untrusted
#: code -- the single most likely way to defeat the whole setup.
FIXED_ENV = {
    "PATH": FIXED_PATH,
    "LANG": "C.UTF-8",
    "HOME": WORK_DIR,
    "TMPDIR": "/tmp",
}

# --- facts: buffer sizes ---------------------------------------------------
#
# Not security policy, just memory bounds chosen to be small enough to be
# harmless and large enough not to matter. Constants because nothing has
# asked for them to vary.

#: stdout/stderr are read in chunks of this size. A memory bound, not a clock.
READ_CHUNK_BYTES = 65536

#: How much stderr to keep for post-mortem. Bounded ring buffer; without it an
#: unread stderr pipe fills and the child blocks in write() forever.
STDERR_TAIL_BYTES = 4096