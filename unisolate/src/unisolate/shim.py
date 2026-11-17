#!/usr/bin/env python3
"""The shim: perform the six setup steps, then become the child.

Runs as root, freshly exec'd (so: single-threaded, no inherited locks), and
exits either by exec'ing the child or by reporting failure on a dedicated fd.

    shim.py <spec_fd> <error_fd> <uid> <gid> <cgroup_dir> -- <command...>

Why a separate process instead of subprocess(preexec_fn=...): fork() from a
multithreaded process copies only the calling thread, so any lock another
thread held arrives in the child with no owner. The child then hangs on its
first malloc, unpredictably. exec is what makes this process single-threaded
-- it is not that we chose single-threading, it is that exec discards the
address space. See 架构设计.md §3.1.

The six steps and their order are not negotiable (§3.2):

    1  unshare(NEWNS | NEWNET | NEWIPC)
    2  mount / MS_REC | MS_PRIVATE
    3  tmpfs over the masked dirs; tmpfs on the work dir
    4  write the spec's files into the work dir
    5  join the cgroup
    6  drop privileges

After setuid(uid) there is no CAP_SYS_ADMIN, so 1-5 must come first. Any
reordering fails; the failure mode of getting this wrong is a confusing
EPERM much later, not an immediate error.
"""

from __future__ import annotations

import ctypes
import json
import os
import select
import shutil
import sys
import time

libc = ctypes.CDLL("libc.so.6", use_errno=True)

# These mirror config.py, restated here because the shim must be able to run
# with nothing but the standard library: it is exec'd by path as root, and
# importing the unisolate package would put the whole package on the trust
# path of the most privileged process in the system. Kept deliberately small.
CLONE_NEWNS = 0x00020000
CLONE_NEWNET = 0x40000000
CLONE_NEWIPC = 0x08000000
MSG_RECURSIVE = 16384
MSG_PRIVATE = 1 << 18
MSG_NOSUID = 2
MSG_NODEV = 4

MASK_DIRS = ("/mnt", "/root", "/home", "/tmp", "/dev/shm")
FIXED_PATH = "/usr/local/bin:/usr/bin:/bin"

EXIT_SETUP_FAILED = 90

#: How long to wait for the parent to send the spec before giving up.
#:
#: Short on purpose. This process is root and -- until step 5 -- is in no
#: cgroup, so NOTHING can kill it. A generous timeout would mean a root
#: process parked for however long the caller is stuck, visible to nobody.
#: A spec is a few megabytes at most and arrives in one or two reads over a
#: pipe, so ten seconds is already far more than a healthy caller needs.
SPEC_IDLE_TIMEOUT_S = 10.0


class SetupFailure(Exception):
    """A step failed. Carries which one, so the caller never parses prose."""

    def __init__(self, step: str, detail: str):
        super().__init__(f"{step}: {detail}")
        self.step = step
        self.detail = detail


def main(argv: list[str]) -> int:
    # --- parse argv --------------------------------------------------------
    # Failure here cannot be reported on error_fd reliably (we may not have
    # parsed it yet), so a malformed call exits with stderr text only. This
    # is a programming error in the caller, not a runtime condition.
    try:
        sep = argv.index("--")
        spec_fd, error_fd, uid, gid, cgroup_dir = (
            int(argv[0]), int(argv[1]), int(argv[2]), int(argv[3]), argv[4]
        )
        command = argv[sep + 1:]
        if not command:
            raise ValueError("empty command")
    except (ValueError, IndexError) as e:
        sys.stderr.write(f"shim: bad argv: {e}\n")
        return EXIT_SETUP_FAILED

    # Refuse to hand root to the child. The whole point of this process is to
    # STOP being root before the untrusted code starts; accepting uid 0 makes
    # every isolation step above cosmetic. Negative ids are refused too:
    # setuid(-1) fails with EINVAL deep in the drop-privileges step, which
    # reads like a system fault rather than the bad argument it is.
    if uid <= 0 or gid <= 0:
        _report(error_fd, "validate",
                f"refusing uid/gid {uid}:{gid}; must both be positive and nonzero "
                f"(the child must never run as root)")
        return EXIT_SETUP_FAILED

    # Read the spec before touching the environment: if the caller handed us
    # something unparseable, better to say so now than halfway through.
    try:
        spec = _read_spec(spec_fd)
    except SetupFailure as e:
        _report(error_fd, e.step, e.detail)
        return EXIT_SETUP_FAILED
    except Exception as e:  # noqa: BLE001 -- report anything, never crash silently
        _report(error_fd, "read-spec", repr(e))
        return EXIT_SETUP_FAILED

    try:
        _six_steps(spec, uid, gid, cgroup_dir, spec_fd)
    except SetupFailure as e:
        _report(error_fd, e.step, e.detail)
        return EXIT_SETUP_FAILED
    except Exception as e:  # noqa: BLE001
        _report(error_fd, "unexpected", repr(e))
        return EXIT_SETUP_FAILED

    work_dir = spec.get("workDir", "/work")

    # --- become the child --------------------------------------------------
    # Everything below this line runs as the unprivileged uid.
    #
    # resolve runs AFTER the drop on purpose: the check must reflect what the
    # child can actually execute, not what root could.
    try:
        exe = _resolve(command[0])
    except SetupFailure as e:
        _report(error_fd, e.step, e.detail)
        return EXIT_SETUP_FAILED

    # The error fd must survive long enough to report a failed exec, but the
    # child must never inherit it -- a child holding the error fd could write
    # fake setup failures, and the fd number would be reused unpredictably.
    # CLOEXEC is exactly this: closed by a successful exec, still ours if the
    # exec fails.
    try:
        os.set_inheritable(error_fd, False)
    except OSError:
        pass

    try:
        os.execve(exe, command, _child_env(work_dir))
    except OSError as e:
        # execve raises; it does not return an errno. Getting this wrong once
        # meant a child died with exit 1 and an empty error fd, which is
        # indistinguishable from any other crash.
        _report(error_fd, "exec", f"{exe}: {e.strerror}")
        return EXIT_SETUP_FAILED

    return EXIT_SETUP_FAILED  # unreachable; execve either replaces us or raised


def _resolve(prog: str) -> str:
    """Turn command[0] into an absolute executable path, or explain why not.

    Two shapes, and the distinction matters for the error message:

      contains a slash  -> a path the caller chose. Check it directly; a PATH
                           search would be wrong and the failure ("not in
                           PATH") would send the reader looking in the wrong
                           place.
      a bare name       -> search FIXED_PATH, which is the child's PATH. Not
                           the caller's: a name the child cannot find is not
                           runnable, however visible it was to us.
    """
    if "/" in prog:
        if not prog:
            raise SetupFailure("resolve-command", "empty command name")
        if not os.path.exists(prog):
            raise SetupFailure("resolve-command", f"{prog}: no such file")
        if os.path.isdir(prog):
            raise SetupFailure("resolve-command", f"{prog}: is a directory")
        if not os.access(prog, os.X_OK):
            mode = os.stat(prog).st_mode & 0o777
            raise SetupFailure(
                "resolve-command",
                f"{prog}: not executable (mode {mode:o}). Files written into the "
                f"work dir are 0444 by design -- interpreters read them as "
                f"arguments, they are not run directly",
            )
        return prog

    if not prog:
        raise SetupFailure("resolve-command", "empty command name")

    exe = shutil.which(prog, path=FIXED_PATH)
    if exe is None:
        raise SetupFailure("resolve-command", f"{prog} not found in {FIXED_PATH}")
    return exe


# --- the six steps ---------------------------------------------------------


def _six_steps(spec: dict, uid: int, gid: int, cgroup_dir: str, spec_fd: int) -> None:
    work_dir = spec.get("workDir", "/work")

    # Own session before anything that could signal a process group. Without
    # this, a child calling kill(0) hits the caller's group and takes the
    # caller down with it.
    #
    # EPERM here means we are ALREADY a session leader, which happens when
    # the caller passed start_new_session=True to Popen. That is not a
    # failure -- the caller did the work for us. Treating it as one would make
    # a perfectly ordinary subprocess argument break every spawn, and the
    # error ("Operation not permitted" on a step called setsid) would point
    # nowhere useful.
    try:
        os.setsid()
    except OSError as e:
        if os.getpid() != os.getsid(0):
            raise SetupFailure("setsid", os.strerror(e.errno)) from e
        # else: already in a session of our own; nothing to do.

    # Step 1 -- namespaces. One unshare per flag so a failure names the flag
    # that failed instead of "unshare returned EPERM".
    for flag_name, flag in (("NEWNS", CLONE_NEWNS),
                            ("NEWNET", CLONE_NEWNET),
                            ("NEWIPC", CLONE_NEWIPC)):
        if libc.unshare(flag) != 0:
            err = ctypes.get_errno()
            raise SetupFailure(f"unshare-{flag_name}", os.strerror(err))

    # Step 2 -- stop this namespace's mounts from propagating to the host.
    _mount(None, "/", None, MSG_RECURSIVE | MSG_PRIVATE)

    # Step 3 -- mask and mount. Masking replaces each directory with a fresh
    # empty tmpfs: not sealed, still writable, but no longer shared with the
    # host or with any other child.
    for d in MASK_DIRS:
        if os.path.isdir(d):
            _mount("none", d, "tmpfs", MSG_NOSUID | MSG_NODEV)

    if not os.path.isdir(work_dir):
        raise SetupFailure("mount-work", f"{work_dir} does not exist on the host")
    _mount("none", work_dir, "tmpfs", MSG_NOSUID | MSG_NODEV)

    # Step 4 -- write the code in. Flat names only: a nested name would be a
    # path traversal hole straight out of the tmpfs.
    for name, content in spec.get("files", {}).items():
        if "/" in name or name in (".", ".."):
            raise SetupFailure("write-files", f"bad file name: {name!r}")
        path = os.path.join(work_dir, name)
        try:
            with open(path, "w") as f:
                f.write(content)
            os.chmod(path, 0o444)   # readable and executable-by-interpreter, not writable
        except OSError as e:
            raise SetupFailure("write-files", f"{path}: {e}") from e

    # Step 5 -- join the cgroup while still privileged. Doing this AFTER
    # setuid would fail (no permission to write cgroup.procs), and doing it
    # after exec would miss the child's own startup CPU entirely (Step0 §7).
    try:
        with open(os.path.join(cgroup_dir, "cgroup.procs"), "w") as f:
            f.write(str(os.getpid()))
    except OSError as e:
        raise SetupFailure("cgroup", os.strerror(e.errno)) from e

    # Step 6 -- drop privileges. Irreversible; everything before this needed
    # root, everything after must not have it.
    try:
        os.setgroups([])
        os.setgid(gid)
        os.setuid(uid)
        os.chdir(work_dir)
        os.close(spec_fd)       # the spec is consumed; the child must not see it
    except OSError as e:
        raise SetupFailure("drop-privileges", os.strerror(e.errno)) from e


def _mount(source, target: str, fstype, flags: int) -> None:
    def enc(v):
        return v.encode() if isinstance(v, str) else v

    if libc.mount(enc(source), enc(target), enc(fstype), flags, None) != 0:
        err = ctypes.get_errno()
        raise SetupFailure(f"mount {target}", os.strerror(err))


# --- helpers ---------------------------------------------------------------


def _read_spec(fd: int) -> dict:
    """One JSON object, read to EOF. The parent closes its end afterwards.

    Bounded by an idle timeout rather than a total one: a large spec arrives
    in several reads and each one may legitimately take a moment, but a gap
    this long means the writer is gone.

    The timeout exists because this process is root and, at the point this
    runs, is not yet in a cgroup -- so nothing can kill it. If the caller dies
    or hangs between starting us and closing the pipe, an unbounded read would
    leave a root process parked forever with no supervisor and no limit.
    Killing ourselves is strictly better: the caller's own cleanup handles a
    dead child, and a dead child cannot be exploited.
    """
    chunks: list[bytes] = []
    deadline = time.monotonic() + SPEC_IDLE_TIMEOUT_S
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SetupFailure("read-spec", f"no spec data for {SPEC_IDLE_TIMEOUT_S}s")
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            raise SetupFailure("read-spec", f"no spec data for {SPEC_IDLE_TIMEOUT_S}s")
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
        deadline = time.monotonic() + SPEC_IDLE_TIMEOUT_S   # progress resets the clock
    if not chunks:
        raise SetupFailure("read-spec", "spec pipe was closed without any data")
    try:
        spec = json.loads(b"".join(chunks).decode())
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise SetupFailure("read-spec", f"spec is not valid JSON: {e}") from e
    return _validate_spec(spec)


def _validate_spec(spec) -> dict:
    """Reject a malformed spec here, with the caller's mistake named.

    Without this, a wrong type surfaces much later as an AttributeError from
    somewhere inside the six steps, reported as "unexpected" -- which tells
    the caller nothing about what they did wrong. Everything below is an
    assumption the rest of the file makes; stating them once, up front, is
    the difference between a fixable error and a stack trace.
    """
    if not isinstance(spec, dict):
        raise SetupFailure("validate-spec", f"spec must be a JSON object, got {type(spec).__name__}")

    files = spec.get("files", {})
    if not isinstance(files, dict):
        raise SetupFailure("validate-spec", f"spec.files must be an object, got {type(files).__name__}")
    for name, content in files.items():
        if not isinstance(name, str):
            raise SetupFailure("validate-spec", f"spec.files keys must be strings, got {type(name).__name__}")
        if not isinstance(content, str):
            raise SetupFailure(
                "validate-spec",
                f"spec.files[{name!r}] must be a string, got {type(content).__name__}",
            )

    work_dir = spec.get("workDir", "/work")
    if not isinstance(work_dir, str):
        raise SetupFailure("validate-spec", f"spec.workDir must be a string, got {type(work_dir).__name__}")
    # The work dir becomes a tmpfs mount point and the child's cwd. Anything
    # that is not an ordinary absolute path is refused, and "/" especially:
    # mounting a tmpfs over the root would replace the entire filesystem view
    # with an empty one, and the only reason it "worked" in testing is that
    # the command had already been resolved to an absolute path and exec'd
    # from the old mount. That is luck, not correctness.
    if not work_dir.startswith("/") or work_dir == "/":
        raise SetupFailure(
            "validate-spec",
            f"spec.workDir must be an absolute path other than '/', got {work_dir!r}")
    if "/../" in work_dir or work_dir.endswith("/.."):
        raise SetupFailure("validate-spec",
                           f"spec.workDir must not contain '..', got {work_dir!r}")

    return {"files": files, "workDir": work_dir}


def _report(error_fd: int, step: str, detail: str) -> None:
    """Tell the caller which step failed. Structured, one line, then done."""
    try:
        os.write(error_fd, (json.dumps({"step": step, "detail": detail}) + "\n").encode())
    except OSError:
        pass


def _child_env(work_dir: str) -> dict:
    """The child's environment: this, and nothing else.

    Built from scratch, never inherited. The caller's environment holds
    paths, tokens and socket addresses; handing it to untrusted code is the
    single easiest way to defeat everything else in this file.
    """
    return {
        "PATH": FIXED_PATH,
        "LANG": "C.UTF-8",
        "HOME": work_dir,
        "TMPDIR": "/tmp",
    }


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))