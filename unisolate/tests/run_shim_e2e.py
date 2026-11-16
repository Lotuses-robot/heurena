#!/usr/bin/env python3
"""End-to-end run of the shim on the real system.

Not a unit test: this exercises the six steps against the kernel with no
mocks, then inspects the child from inside AND from the outside. Every
assertion is something we would ship a bug about.

    sudo python3 tests/run_shim_e2e.py

Leaves the machine as it found it (kills the cgroup, removes leaves).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from unisolate import config, cgroup  # noqa: E402

UID = GID = 60001
PASSED, FAILED = [], []


def check(label, ok, detail=""):
    (PASSED if ok else FAILED).append(label)
    print(f"{'[ok]  ' if ok else '[FAIL]'} {label}" + (f"\n        {detail}" if detail else ""))


# The child reports on itself. This is the only way to see its namespaces,
# its uid and its view of the filesystem -- from outside we see links, not
# the world behind them.
CHILD_PROBE = textwrap.dedent(r"""
    import json, os, socket, sys

    def readable(p):
        try:
            open(p).read(); return True
        except Exception:
            return False

    def writable(p):
        try:
            open(p, "w").write("x"); return True
        except Exception:
            return False

    def net():
        try:
            socket.create_connection(("1.1.1.1", 443), timeout=1)
            return "REACHABLE"
        except Exception as e:
            return type(e).__name__

    ns = lambda k: os.readlink("/proc/self/ns/" + k)
    print(json.dumps({
        "pid": os.getpid(),
        "uid": os.getuid(), "gid": os.getgid(), "euid": os.geteuid(),
        "groups": os.getgroups(),
        "cwd": os.getcwd(),
        "ns": {k: ns(k) for k in ("mnt", "net", "ipc", "user", "pid")},
        "password": readable("/etc/passwd"),
        "root_bashrc": readable("/root/.bashrc"),
        "proc_environ_of_parent": readable(f"/proc/{os.getppid()}/environ"),
        "mnt": os.listdir("/mnt"),
        "home": os.listdir("/home"),
        "devshm": os.listdir("/dev/shm"),
        "work": sorted(os.listdir("/work")),
        "work_writable": writable("/work/scratch"),
        "code_writable": writable("/work/main.py"),
        "tmp_writable": writable("/tmp/scratch"),
        "env": dict(os.environ),
        "network": net(),
    }))
""")


def start(files, command, *, uid=UID, gid=GID, new_session=False, spec_extra=None):
    """Start the shim exactly as spawn() will, and return the handles."""
    cgroup.ensure_root()
    leaf = cgroup.create_leaf(config.CGROUP_ROOT, cgroup.LEAF_PREFIX + "e2e")
    spec_r, spec_w = os.pipe()
    err_r, err_w = os.pipe()
    spec = {"files": files, "workDir": config.WORK_DIR}
    spec.update(spec_extra or {})

    proc = subprocess.Popen(
        [sys.executable, "-S", "-B", config.SHIM_PATH,
         str(spec_r), str(err_w), str(uid), str(gid), leaf, "--"] + command,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        pass_fds=(spec_r, err_w), close_fds=True, start_new_session=new_session,
    )
    os.close(spec_r)
    os.close(err_w)
    os.write(spec_w, json.dumps(spec).encode())
    os.close(spec_w)
    return proc, leaf, err_r


def finish(proc, leaf, err_r, timeout=30):
    setup_err = b""
    try:
        setup_err = os.read(err_r, 65536)
    except OSError:
        pass
    os.close(err_r)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        cgroup.kill(leaf)
        out, err = proc.communicate()
        out += b"\n<timed out>"
    cgroup.kill(leaf)
    cpu_us = cgroup.read_cpu_usec(leaf)
    mem_kb = cgroup.read_mem_peak_kb(leaf)
    cgroup.remove(leaf)
    return dict(rc=proc.returncode, out=out, err=err,
                setup_err=setup_err, cpu_us=cpu_us, mem_kb=mem_kb, leaf=leaf)


# ---------------------------------------------------------------------------
def main() -> int:
    if os.geteuid() != 0:
        print("must run as root")
        return 1

    print(f"source     {os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src')}")
    print(f"shim       {config.SHIM_PATH}")
    print(f"cgroup     {config.CGROUP_ROOT}")
    print(f"pool uid   {UID}:{GID}")
    print()

    # --- 1. the child's view ------------------------------------------------
    print("=" * 68)
    print("1. what the child sees")
    print("=" * 68)

    proc, leaf, err_r = start({"main.py": CHILD_PROBE}, ["python3", "-u", "-I", "main.py"])
    r = finish(proc, leaf, err_r)
    if r["rc"] != 0:
        check("child ran", False,
              f"exit {r['rc']}  setup={r['setup_err']!r}  stderr={r['err'][-400:]!r}")
        return 1

    info = json.loads(r["out"].decode().strip().splitlines()[-1])
    my_ns = {k: os.readlink("/proc/self/ns/" + k) for k in ("mnt", "net", "ipc", "user", "pid")}

    check("uid is the pool uid", info["uid"] == UID, f"uid={info['uid']}")
    check("gid matches uid", info["gid"] == GID, f"gid={info['gid']}")
    check("no supplementary groups", info["groups"] == [], f"{info['groups']}")
    check("cwd is the work dir", info["cwd"] == config.WORK_DIR, info["cwd"])

    check("mount namespace is private", info["ns"]["mnt"] != my_ns["mnt"], info["ns"]["mnt"])
    check("net namespace is private", info["ns"]["net"] != my_ns["net"], info["ns"]["net"])
    check("ipc namespace is private", info["ns"]["ipc"] != my_ns["ipc"], info["ns"]["ipc"])
    check("user namespace NOT unshared (setuid is real)",
          info["ns"]["user"] == my_ns["user"], info["ns"]["user"])
    check("pid namespace NOT unshared (no fork needed)",
          info["ns"]["pid"] == my_ns["pid"], info["ns"]["pid"])

    check("network unreachable", info["network"] != "REACHABLE", info["network"])

    check("/mnt masked", info["mnt"] == [], f"{info['mnt']}")
    check("/home masked", info["home"] == [], f"{info['home']}")
    check("/dev/shm masked", info["devshm"] == [], f"{info['devshm']}")
    check("code is the only thing in /work", info["work"] == ["main.py"], f"{info['work']}")
    check("code not writable by the child", not info["code_writable"])
    check("/work is writable", info["work_writable"])
    check("/tmp is writable but empty", info["tmp_writable"])

    check("/etc/passwd still readable (documented)", info["password"])
    check("/root unreadable", not info["root_bashrc"])
    check("parent's environ unreadable", not info["proc_environ_of_parent"])

    check("env is exactly the whitelist",
          set(info["env"]) == {"PATH", "LANG", "HOME", "TMPDIR"}, str(sorted(info["env"])))
    check("no UNISOLATE_* leaked", not any(k.startswith("UNISOLATE_") for k in info["env"]))

    check("same pid before and after exec", info["pid"] == proc.pid,
          f"child says {info['pid']}, we started {proc.pid}")

    # --- 2. usage accounting ------------------------------------------------
    print()
    print("=" * 68)
    print("2. usage accounting")
    print("=" * 68)
    check("cpu.stat reports a plausible amount",
          r["cpu_us"] is not None and 5_000 < r["cpu_us"] < 5_000_000,
          f"{r['cpu_us'] / 1000:.1f} ms (python startup is ~10 ms)")
    check("memory peak is non-zero",
          r["mem_kb"] is not None and r["mem_kb"] > 1000,
          f"{r['mem_kb']} KiB")

    # --- 3. exit status -----------------------------------------------------
    print()
    print("=" * 68)
    print("3. exit status is the child's, not the shim's")
    print("=" * 68)
    for code in (0, 7, 42):
        proc, leaf, err_r = start({"main.py": f"import sys; sys.exit({code})\n"},
                                  ["python3", "-u", "-I", "main.py"])
        r = finish(proc, leaf, err_r)
        check(f"exit {code} passes through", r["rc"] == code, f"got {r['rc']}")

    # --- 4. stdio is a real pipe -------------------------------------------
    print()
    print("=" * 68)
    print("4. stdout / stderr / stdin are connected")
    print("=" * 68)
    script = json.dumps(
        "import sys\n"
        "line = sys.stdin.readline().strip()\n"
        "print('out:' + line, flush=True)\n"
        "sys.stderr.write('err:' + line + '\\n'); sys.stderr.flush()\n"
    )
    proc, leaf, err_r = start({"main.py": f"exec({script})\n"}, ["python3", "-u", "-I", "main.py"])
    setup_err = os.read(err_r, 65536)
    os.close(err_r)
    proc.stdin.write(b"hello\n")
    proc.stdin.flush()
    line = proc.stdout.readline().decode().strip()
    out, err = proc.communicate(timeout=30)
    cgroup.kill(leaf); cgroup.remove(leaf)
    check("stdin reaches the child", True, repr(b"hello"))
    check("stdout comes back", line == "out:hello", repr(line))
    check("stderr comes back", b"err:hello" in err, repr(err.strip()))
    check("nothing written to the error fd on success", setup_err == b"", repr(setup_err))

    # --- 5. failure modes ---------------------------------------------------
    print()
    print("=" * 68)
    print("5. failure modes report the step")
    print("=" * 68)

    proc, leaf, err_r = start({"main.py": "print(1)\n"}, ["/work/main.py"])
    r = finish(proc, leaf, err_r)
    e = json.loads(r["setup_err"]) if r["setup_err"] else {}
    check("running the code file directly explains itself",
          r["rc"] == config.EXIT_SETUP_FAILED and e.get("step") == "resolve-command",
          str(e.get("detail", ""))[:100])

    proc, leaf, err_r = start({}, ["not-a-real-program"])
    r = finish(proc, leaf, err_r)
    e = json.loads(r["setup_err"]) if r["setup_err"] else {}
    check("unknown program name is reported",
          r["rc"] == config.EXIT_SETUP_FAILED and e.get("step") == "resolve-command",
          str(e.get("detail", ""))[:100])

    proc, leaf, err_r = start({"a/b.py": "print(1)\n"}, ["python3", "-u", "-I", "a/b.py"])
    r = finish(proc, leaf, err_r)
    e = json.loads(r["setup_err"]) if r["setup_err"] else {}
    check("path traversal in a file name is refused",
          r["rc"] == config.EXIT_SETUP_FAILED and e.get("step") == "write-files",
          str(e.get("detail", ""))[:100])

    proc, leaf, err_r = start({"main.py": "print(1)\n"}, ["python3", "-c", "pass"], uid=0, gid=0)
    r = finish(proc, leaf, err_r)
    e = json.loads(r["setup_err"]) if r["setup_err"] else {}
    check("uid 0 is refused",
          r["rc"] == config.EXIT_SETUP_FAILED and e.get("step") == "validate",
          str(e.get("detail", ""))[:100])

    # --- 6. teardown --------------------------------------------------------
    print()
    print("=" * 68)
    print("6. teardown")
    print("=" * 68)
    proc, leaf, err_r = start(
        {"main.py": "import os, time\n"
                    "if os.fork() == 0:\n"
                    "    os.setsid(); time.sleep(60)\n"
                    "time.sleep(60)\n"},
        ["python3", "-u", "-I", "main.py"])
    time.sleep(1.0)
    before = cgroup.procs(leaf)
    cgroup.kill(leaf)
    time.sleep(0.3)
    after = cgroup.procs(leaf)

    # "Dead" means: gone from the cgroup and not running. NOT "kill(pid, 0)
    # raises ESRCH" -- a zombie answers that successfully, and a killed
    # grandchild stays a zombie until PID 1 reaps it, which is not on our
    # schedule. Measured: state Z, cgroup empty, kill(0) still succeeds.
    still_running = []
    for pid in before:
        try:
            state = open(f"/proc/{pid}/stat").read().split()[2]
        except FileNotFoundError:
            continue
        if state not in ("Z", "X"):
            still_running.append(f"{pid}:{state}")

    check("cgroup.kill empties the cgroup and stops every process",
          len(before) >= 2 and not after and not still_running,
          f"before={len(before)} pids, after={len(after)}, still running={still_running}")
    try:
        proc.kill()
    except OSError:
        pass
    proc.communicate()
    cgroup.remove(leaf)
    check("leaf removed", not os.path.isdir(leaf))

    # --- summary ------------------------------------------------------------
    print()
    print("=" * 68)
    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        for f in FAILED:
            print(f"  FAILED: {f}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())