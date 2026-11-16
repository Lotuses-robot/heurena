#!/usr/bin/env python3
"""Prototype shim — proves the six-step setup sequence, then execs the Player.

This is a THROWAWAY PROBE, not unisolate. Its only job is to answer
「架构设计.md §八-4/5」: after exec, do cgroup / namespaces / uid / pipes
all survive, and what does the whole hop cost?

Invoked by probe_step0.py as root:

    shim_probe.py <files-fd> <uid> <gid> <cgroup-dir> -- <command...>

<files-fd> carries one JSON line: {"files": {"name": "content", ...}}

Order matters and is fixed (S25): unshare → mount → cgroup → setuid → exec.
Doing any of it after setuid fails: we no longer have CAP_SYS_ADMIN.
"""

import ctypes
import json
import os
import shutil
import sys

CLONE_NEWNS = 0x00020000
CLONE_NEWNET = 0x40000000
CLONE_NEWIPC = 0x08000000
MS_REC = 16384
MS_PRIVATE = 1 << 18
MS_NOSUID = 2
MS_NODEV = 4

FIXED_PATH = "/usr/local/bin:/usr/bin:/bin"
MASK_DIRS = ["/mnt", "/root", "/home", "/tmp", "/dev/shm"]
WORK = "/work"

libc = ctypes.CDLL("libc.so.6", use_errno=True)


def die(step, err=None):
    """Report which step failed. The sandbox turns this into spawn_failed."""
    msg = {"step": step}
    if err is not None:
        msg["error"] = err if isinstance(err, str) else os.strerror(err)
    sys.stderr.write("UNISOLATE_SETUP_ERROR " + json.dumps(msg) + "\n")
    sys.stderr.flush()
    os._exit(90)


def mount(src, target, fstype, flags=0):
    r = libc.mount(
        src if isinstance(src, bytes) or src is None else src.encode(),
        target.encode(),
        fstype.encode() if fstype else None,
        flags,
        None,
    )
    if r != 0:
        die("mount " + target, ctypes.get_errno())


def main(argv):
    try:
        sep = argv.index("--")
        files_fd, uid, gid, cgdir = int(argv[0]), int(argv[1]), int(argv[2]), argv[3]
        command = argv[sep + 1:]
    except (ValueError, IndexError):
        die("argv")

    # ---- read the files blob before doing anything else -------------------
    try:
        chunks = []
        while True:
            b = os.read(files_fd, 65536)
            if not b:
                break
            chunks.append(b)
        spec = json.loads(b"".join(chunks).decode())
    except Exception as e:  # noqa: BLE001 - probe: report anything
        die("read-spec", repr(e))

    # ---- 0. own session, before anything that could signal a group --------
    try:
        os.setsid()
    except OSError as e:
        die("setsid", e.errno)

    # ---- 1. namespaces (one call per flag, so a failure names the culprit) -
    for name, flag in (("NEWNS", CLONE_NEWNS), ("NEWNET", CLONE_NEWNET), ("NEWIPC", CLONE_NEWIPC)):
        if libc.unshare(flag) != 0:
            die("unshare " + name, ctypes.get_errno())

    # ---- 2. stop mount propagation from leaking to the host ---------------
    mount(None, "/", None, MS_REC | MS_PRIVATE)

    # ---- 3. mask the sensitive dirs, then mount a private /work -----------
    for d in MASK_DIRS:
        if os.path.isdir(d):
            mount("none", d, "tmpfs", MS_NOSUID | MS_NODEV)
    if not os.path.isdir(WORK):
        die("prep /work", "/work missing on host (create it once at install)")
    mount("none", WORK, "tmpfs", MS_NOSUID | MS_NODEV)

    # ---- 4. write the code into the private tmpfs ------------------------
    # names are flat on purpose: a nested name would be a path-traversal hole.
    try:
        for name, content in spec.get("files", {}).items():
            if "/" in name or name in (".", ".."):
                die("write-files", "bad file name: " + name)
            path = os.path.join(WORK, name)
            with open(path, "w") as f:
                f.write(content)
            os.chmod(path, 0o444)  # Player can read its code, not modify it
    except OSError as e:
        die("write-files", e.errno)

    # ---- 5. enter the cgroup (still root) --------------------------------
    try:
        with open(os.path.join(cgdir, "cgroup.procs"), "w") as f:
            f.write(str(os.getpid()))
    except OSError as e:
        die("cgroup", e.errno)

    # resolve the command now, while we still have a known-good PATH
    exe = shutil.which(command[0], path=FIXED_PATH)
    if not exe:
        die("resolve-command", command[0] + " not found in " + FIXED_PATH)

    # ---- 6. drop privileges, then exec ----------------------------------
    try:
        os.setgroups([])
        os.setgid(gid)
        os.setuid(uid)
        os.chdir(WORK)
        os.close(files_fd)  # the spec is consumed; Player must not see it
    except OSError as e:
        die("drop-privileges", e.errno)

    env = {
        "PATH": FIXED_PATH,
        "LANG": "C.UTF-8",
        "HOME": WORK,
        "TMPDIR": "/tmp",
    }
    os.execve(exe, command, env)


if __name__ == "__main__":
    main(sys.argv[1:])
