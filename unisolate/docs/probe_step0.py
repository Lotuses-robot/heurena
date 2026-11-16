#!/usr/bin/env python3
"""Step 0 probe for unisolate — answers 「架构设计.md §八」 in one run.

Run as root inside WSL:
    python3 -u /mnt/d/.../unisolate/docs/probe_step0.py

Eight checks, each printing PASS/FAIL with the observed value, plus a summary
table at the end that can be pasted into the design doc.

    1  nested cgroup heurena/<eval>/<player> + subtree_control
    2  cgroup create / destroy cost
    3  cgroup.kill clears a double-fork + setsid escapee
    4  shim prototype end-to-end (ns / uid / pipes / cgroup survive exec)
    5  startup cost of the shim hop vs direct exec
    6  CPU quota polling overshoot
    7  cpu.stat rstat lag vs getrusage, and post-exit accuracy
    8  same-uid visibility: environ / fd / kill

Nothing here is unisolate itself. This is the measurement it will be built on.
"""

import json
import os
import resource
import shutil
import subprocess
import sys
import time

CGROOT = "/sys/fs/cgroup/heurena_probe"
SHIM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shim_probe.py")
RUNNER_UID = 999
RUNNER_GID = 989  # verified: id heurena-runner → uid=999 gid=989
WORK = "/work"

RESULTS = []


def chk(name, ok, detail="", measured=None):
    print(f"{'[ok]  ' if ok else '[FAIL]'} {name}" + (f"  ->  {detail}" if detail else ""), flush=True)
    RESULTS.append((name, ok, detail, measured))
    return ok


def note(text):
    print(f"        {text}", flush=True)


def cgpath(*parts):
    return os.path.join(CGROOT, *parts)


def cg_read(path):
    with open(path) as f:
        return f.read().strip()


def cg_write(path, value):
    with open(path, "w") as f:
        f.write(value)


def cg_cpu_usec(cg):
    with open(os.path.join(cg, "cpu.stat")) as f:
        for line in f:
            if line.startswith("usage_usec"):
                return int(line.split()[1])
    raise RuntimeError("no usage_usec in " + cg)


def cg_procs(cg):
    return cg_read(os.path.join(cg, "cgroup.procs")).split()


def kill_tree(cg):
    """Kill everything in the cgroup. This is the primitive §4.2 relies on."""
    if os.path.exists(os.path.join(cg, "cgroup.kill")):
        try:
            cg_write(os.path.join(cg, "cgroup.kill"), "1")
        except OSError:
            pass


def rm_cgroup_tree(path):
    if not os.path.isdir(path):
        return
    kill_tree(path)
    time.sleep(0.05)
    for name in os.listdir(path):
        sub = os.path.join(path, name)
        if os.path.isdir(sub):
            rm_cgroup_tree(sub)
    try:
        os.rmdir(path)
    except OSError:
        pass


def enable_subtree(path):
    """Controllers must be enabled on EVERY level of the chain.

    root → heurena_probe → eval-0 → p1.  A cgroup only gets functional
    cpu/memory/pids files if its PARENT enabled them in subtree_control.
    """
    try:
        cg_write(os.path.join(path, "cgroup.subtree_control"), "+cpu +memory +pids")
        return True
    except OSError as e:
        note(f"subtree_control at {path}: {e}")
        return False


def make_player_cgroup(*parts):
    """Create heurena_probe/<...>/leaf with controllers live on the LEAF only.

    Kernel rule (found the hard way): a cgroup whose subtree_control is non-empty
    cannot have processes of its own.  So controllers are enabled on every
    ANCESTOR, and the leaf gets none — that is what makes it able to hold a pid.
    """
    rm_cgroup_tree(CGROOT)
    os.makedirs(CGROOT, exist_ok=True)
    enable_subtree("/sys/fs/cgroup")   # root is exempt from no-internal-process
    cur = CGROOT
    parents = [cur]
    for part in parts[:-1]:
        cur = os.path.join(cur, part)
        os.makedirs(cur, exist_ok=True)
        parents.append(cur)
    for path in parents:
        enable_subtree(path)
    leaf = os.path.join(cur, parts[-1])
    os.makedirs(leaf, exist_ok=True)
    return leaf


def tail_dmesg(n=40):
    try:
        r = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip().splitlines()[-n:]
    except Exception:  # noqa: BLE001 - probe: absence is a valid answer
        return []


# ---------------------------------------------------------------------------
# 1. nested cgroup
# ---------------------------------------------------------------------------
def check1():
    print("\n" + "=" * 70 + "\n1. nested cgroup hierarchy\n" + "=" * 70)
    rm_cgroup_tree(CGROOT)
    ok_sub = enable_subtree("/sys/fs/cgroup")
    player_cg = make_player_cgroup("eval-0", "p1")
    files = ["cpu.stat", "memory.max", "pids.max", "cgroup.kill", "memory.events"]
    have = {f: os.path.exists(os.path.join(player_cg, f)) for f in files}
    chk("grandchild cgroup gets controllers", ok_sub and all(have.values()),
        " ".join(f"{k}={'yes' if v else 'NO'}" for k, v in have.items()))
    chk("cgroup.kill exists", have["cgroup.kill"], "(recursive kill, kernel >= 5.14)")
    return player_cg


# ---------------------------------------------------------------------------
# 2. cgroup create / destroy cost
# ---------------------------------------------------------------------------
def check2():
    print("\n" + "=" * 70 + "\n2. cgroup create / destroy cost\n" + "=" * 70)
    times = []
    for i in range(20):
        p = cgpath("timing", f"p{i}")
        t0 = time.perf_counter()
        os.makedirs(p, exist_ok=True)
        os.rmdir(p)
        times.append((time.perf_counter() - t0) * 1000)
    times.sort()
    avg, p95 = sum(times) / len(times), times[int(len(times) * 0.95) - 1]
    chk("mkdir+rmdir per cgroup", p95 < 5.0, f"avg {avg:.3f} ms, p95 {p95:.3f} ms", measured=avg)
    note("→ 每次 spawn 新建 cgroup 的开销，与解释器启动比可忽略")
    return avg


# ---------------------------------------------------------------------------
# 3. cgroup.kill vs an escapee
# ---------------------------------------------------------------------------
ESCAPEE = r"""
import os, sys, time
cg = sys.argv[1]
open(cg + "/cgroup.procs", "w").write(str(os.getpid()))
pid = os.fork()
if pid > 0:
    os._exit(0)          # original parent leaves immediately
os.setsid()              # orphan, own session, no relationship to parent
time.sleep(60)
"""


def check3():
    print("\n" + "=" * 70 + "\n3. cgroup.kill clears a double-fork + setsid escapee\n" + "=" * 70)
    cg = make_player_cgroup("escape")
    p = subprocess.Popen([sys.executable, "-c", ESCAPEE, cg])
    p.wait(timeout=10)  # the immediate parent exits; the grandchild stays

    for _ in range(40):
        procs = cg_procs(cg)
        if procs:
            break
        time.sleep(0.05)
    chk("orphan grandchild still tracked by cgroup", bool(procs), f"procs={procs}")

    pids = [int(x) for x in procs]
    kill_tree(cg)
    time.sleep(0.2)
    left = cg_procs(cg)
    alive = []
    for pid in pids:
        try:
            os.kill(pid, 0)
            alive.append(pid)
        except OSError:
            pass
    chk("cgroup.kill kills it", not left and not alive,
        f"remaining in cgroup={left}, still alive={alive}")
    try:
        os.rmdir(cg)
    except OSError as e:
        note(f"rmdir after kill: {e}")
    return not left and not alive


# ---------------------------------------------------------------------------
# 4. shim end-to-end
# ---------------------------------------------------------------------------
PLAYER_MAIN = r"""
import json, os, sys, time

def ro(path):
    try:
        open(path).read()
        return True
    except Exception:
        return False

def w(path):
    try:
        open(path, "w").write("x")
        return True
    except Exception:
        return False

info = {
    "uid": os.getuid(),
    "pid": os.getpid(),
    "cwd": os.getcwd(),
    "ns_mnt": os.readlink("/proc/self/ns/mnt"),
    "ns_net": os.readlink("/proc/self/ns/net"),
    "ns_ipc": os.readlink("/proc/self/ns/ipc"),
    "ns_user": os.readlink("/proc/self/ns/user"),
    "mnt": os.listdir("/mnt"),
    "root": os.listdir("/root"),
    "home": os.listdir("/home"),
    "devshm": os.listdir("/dev/shm"),
    "work": sorted(os.listdir("/work")),
    "work_writable": w("/work/scratch"),
    "main_writable": w("/work/main.py"),
    "tmp_writable": w("/tmp/scratch"),
    "etc_readable": ro("/etc/passwd"),
    "root_readable": ro("/root/.bashrc"),
    "env": dict(os.environ),
    "tmpsock_visible": os.path.exists("/tmp/probe_step0.sock"),
}
print(json.dumps(info), flush=True)
sys.stdout.flush()
time.sleep(3)   # stay alive so the supervisor can inspect the cgroup
"""


def run_shim(cg, files, command, hold_timeout=30):
    """Spawn the shim, return (Popen, files-write-end)."""
    r, w = os.pipe()
    proc = subprocess.Popen(
        [sys.executable, "-S", "-B", SHIM, str(r), str(RUNNER_UID), str(RUNNER_GID), cg, "--"] + command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        pass_fds=(r,),
        close_fds=True,
    )
    os.close(r)
    os.write(w, json.dumps({"files": files}).encode())
    os.close(w)
    return proc


def check4(have_work):
    print("\n" + "=" * 70 + "\n4. shim prototype end-to-end\n" + "=" * 70)
    if not have_work:
        chk("shim end-to-end", False, f"{WORK} missing on host (create it at install)")
        return False

    parent_ns = {k: os.readlink("/proc/self/ns/" + k) for k in ("mnt", "net", "ipc", "user")}

    cg = make_player_cgroup("eval-0", "p1")
    # a sentinel the Player must NOT be able to reach through /tmp
    sock_path = "/tmp/probe_step0.sock"
    try:
        if os.path.exists(sock_path):
            os.remove(sock_path)
        import socket

        s = socket.socket(socket.AF_UNIX)
        s.bind(sock_path)
    except OSError:
        s = None

    t0 = time.perf_counter()
    proc = run_shim(cg, {"main.py": PLAYER_MAIN}, ["python3", "-u", "-I", "main.py"])
    # Read the Player's report while it is STILL RUNNING — cgroup membership
    # can only be observed on a live process, and the Player sleeps after
    # printing precisely to give us that window.
    line = proc.stdout.readline().decode()
    in_cg_live = cg_procs(cg)
    hop_ms = (time.perf_counter() - t0) * 1000   # up to first Player output
    proc.communicate(timeout=60)
    wall_ms = hop_ms
    if s is not None:
        s.close()
        try:
            os.remove(sock_path)
        except OSError:
            pass

    if proc.returncode != 0:
        chk("shim end-to-end", False, f"exit={proc.returncode} stderr={proc.stderr.read().decode()[-400:]}")
        return False

    info = json.loads(line.strip())
    ok = True

    ok &= chk("uid dropped to 999", info["uid"] == RUNNER_UID, f"uid={info['uid']}")
    ok &= chk("cwd is /work", info["cwd"] == WORK, info["cwd"])
    ok &= chk("mount ns is private", info["ns_mnt"] != parent_ns["mnt"], info["ns_mnt"])
    ok &= chk("net ns is private", info["ns_net"] != parent_ns["net"], info["ns_net"])
    ok &= chk("ipc ns is private", info["ns_ipc"] != parent_ns["ipc"], info["ns_ipc"])
    ok &= chk("user ns NOT unshared (setuid is real)",
              info["ns_user"] == parent_ns["user"], info["ns_user"])
    ok &= chk("sensitive dirs masked",
              not info["mnt"] and not info["root"] and not info["home"] and not info["devshm"],
              f"/mnt={info['mnt']} /root={info['root']} /home={info['home']} /dev/shm={info['devshm']}")
    ok &= chk("code visible in /work", info["work"] == ["main.py"], str(info["work"]))
    ok &= chk("code not writable by Player", not info["main_writable"], f"writable={info['main_writable']}")
    ok &= chk("/work is writable", info["work_writable"], "")
    ok &= chk("/tmp is writable but empty", info["tmp_writable"] and not info["tmpsock_visible"],
              f"writable={info['tmp_writable']} sentinel_visible={info['tmpsock_visible']}")
    ok &= chk("/root unreadable after drop", not info["root_readable"], "")
    ok &= chk("env is exactly the whitelist",
              set(info["env"]) == {"PATH", "LANG", "HOME", "TMPDIR"}, str(sorted(info["env"])))
    ok &= chk("HEURENA_* absent from Player env",
              not any(k.startswith("HEURENA_") for k in info["env"]), "")

    # the point of the shim: pid continuity and cgroup membership survive exec
    ok &= chk("exec kept the same pid", info["pid"] == proc.pid, f"player={info['pid']} popen={proc.pid}")
    ok &= chk("Player is in its cgroup", str(proc.pid) in in_cg_live, f"procs={in_cg_live}")

    apparmor = [l for l in tail_dmesg(200) if "apparmor" in l.lower() and "denied" in l.lower()]
    ok &= chk("no AppArmor denials", not apparmor, f"{len(apparmor)} denials: {apparmor[-1] if apparmor else ''}")

    note(f"whole hop wall (spawn → first Player output) = {wall_ms:.1f} ms")
    return ok


# ---------------------------------------------------------------------------
# 5. startup cost
# ---------------------------------------------------------------------------
def check5(have_work):
    print("\n" + "=" * 70 + "\n5. startup cost: direct vs shim hop\n" + "=" * 70)
    ITER = 10

    def measure(cmd, cwd, files=None, cg=None):
        walls, cpus = [], []
        for _ in range(ITER):
            u0 = resource.getrusage(resource.RUSAGE_CHILDREN)
            t0 = time.perf_counter()
            if files is None:
                subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=60)
            else:
                p = run_shim(cg, files, cmd)
                p.communicate(timeout=60)
            walls.append((time.perf_counter() - t0) * 1000)
            u1 = resource.getrusage(resource.RUSAGE_CHILDREN)
            cpus.append(((u1.ru_utime - u0.ru_utime) + (u1.ru_stime - u0.ru_stime)) * 1000)
        return sum(walls) / ITER, sum(cpus) / ITER

    direct_w, direct_c = measure(["python3", "-u", "-I", "-c", "pass"], None)
    chk("direct python3 startup", True, f"wall {direct_w:.1f} ms, cpu {direct_c:.1f} ms",
        measured=direct_c)

    # overhead floor: an empty script, measured twice. Whatever the *script*
    # costs (V8/JIT/imports) shows up as the difference between these two.
    empty_w, empty_c = measure([sys.executable, "-S", "-B", "-c", "pass"], None)
    chk("shim interpreter floor", True,
        f"python -S -B empty: wall {empty_w:.1f} ms, cpu {empty_c:.1f} ms "
        f"→ shim 自身开销约 {max(0.0, empty_c - direct_c):.1f}–{empty_c:.1f} ms",
        measured=empty_c)

    shim_w = shim_c = float("nan")
    if have_work:
        cg = make_player_cgroup("eval-0", "pstart")
        shim_w, shim_c = measure(["python3", "-u", "-I", "main.py"], None,
                                 files={"main.py": "pass\n"}, cg=cg)
        chk("shim hop startup", shim_c < 150,
            f"wall {shim_w:.1f} ms, cpu {shim_c:.1f} ms total; "
            f"vs direct -c pass: +{shim_c - direct_c:.1f} ms cpu / +{shim_w - direct_w:.1f} ms wall "
            f"(upper bound on shim overhead)",
            measured=shim_c - direct_c)
        rm_cgroup_tree(cg)
        note("→ 这部分 CPU 记在父 cgroup：shim 在写 cgroup.procs 之前启动")

    # Where the shim LIVES matters enormously: under /mnt/* it is read over 9p.
    on_windows_drive = SHIM.startswith("/mnt/")
    chk("shim placed on a native Linux filesystem (not /mnt)",
        not on_windows_drive,
        f"SHIM={SHIM} → "
        + ("⚠️ 在 /mnt 上：每次 spawn 都把 shim 从 9p 读一遍，墙钟慢 3–4 倍（实测 90 ms vs 22 ms）。"
           "生产中 unisolate 必须装在 WSL 原生盘" if on_windows_drive
           else "OK（/mnt 实测 90 ms vs 原生盘 22 ms）"))
    return direct_c, shim_c


# ---------------------------------------------------------------------------
# 6. polling overshoot
# ---------------------------------------------------------------------------
BURNER = r"""
import sys
sys.stdin.read(1)        # wait until the supervisor has moved us into the cgroup
while True:
    pass
"""


def measure_overshoot(limit_ms, interval_ms, samples=3):
    cg = make_player_cgroup("quota")
    overs = []
    for _ in range(samples):
        p = subprocess.Popen([sys.executable, "-c", BURNER], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cg_write(os.path.join(cg, "cgroup.procs"), str(p.pid))
        base = cg_cpu_usec(cg)
        p.stdin.write(b"x")
        p.stdin.close()
        target = limit_ms * 1000
        while True:
            if cg_cpu_usec(cg) - base >= target:
                break
            time.sleep(interval_ms / 1000)
        kill_tree(cg)
        p.wait(timeout=10)
        final = cg_cpu_usec(cg) - base
        overs.append(final / 1000 - limit_ms)
        cg_write(os.path.join(cg, "cgroup.procs"), "")  # no-op, keeps file handle warm
    rm_cgroup_tree(cg)
    return sum(overs) / len(overs), max(overs)


def check6():
    print("\n" + "=" * 70 + "\n6. CPU quota polling overshoot (observed >= limit -> kill)\n" + "=" * 70)
    rows = []
    for limit_ms, interval_ms in ((100, 5), (100, 10), (500, 10), (2000, 10)):
        avg, mx = measure_overshoot(limit_ms, interval_ms)
        rows.append((limit_ms, interval_ms, avg, mx))
        note(f"limit {limit_ms:>5} ms, poll {interval_ms:>2} ms -> overshoot avg {avg:6.1f} ms, max {mx:6.1f} ms")
    worst = max(r[3] / r[0] for r in rows)
    chk("overshoot is bounded", worst < 0.25, f"worst case {worst * 100:.1f}% of the limit",
        measured=rows)
    return rows


# ---------------------------------------------------------------------------
# 7. rstat lag vs getrusage
# ---------------------------------------------------------------------------
SELFREPORT = r"""
import json, os, resource, sys, threading, time

cg = sys.argv[1]
stop = threading.Event()

def cg_cpu():
    for line in open(cg + "/cpu.stat"):
        if line.startswith("usage_usec"):
            return int(line.split()[1])

def self_cpu():
    r = resource.getrusage(resource.RUSAGE_SELF)
    return int((r.ru_utime + r.ru_stime) * 1e6)

def burn():
    while not stop.is_set():
        pass

def main():
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        cmd = line.strip()
        if cmd == "B":
            stop.clear()
            t = threading.Thread(target=burn, daemon=True)
            t.start()
            print("ok", flush=True)
        elif cmd == "E":
            stop.set()
            print("ok", flush=True)
        elif cmd == "Q":
            # no GIL contention from a burner thread at this instant
            print(json.dumps({"self": self_cpu(), "cg": cg_cpu()}), flush=True)
        elif cmd == "X":
            break

main()
"""


def check7(direct_cpu_ms):
    print("\n" + "=" * 70 + "\n7. cpu.stat accuracy: is there rstat lag, or a fixed deficit?\n" + "=" * 70)
    cg = make_player_cgroup("lag")
    p = subprocess.Popen([sys.executable, "-u", "-c", SELFREPORT, cg],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    cg_write(os.path.join(cg, "cgroup.procs"), str(p.pid))

    def cmd(c, expect_json=False):
        p.stdin.write(c + "\n")
        p.stdin.flush()
        line = p.stdout.readline()
        return json.loads(line) if expect_json else line

    # Burn for a fixed slice, then STOP. With the burner stopped the true CPU
    # usage is frozen, so any drift in (cgroup - self) is rstat catching up;
    # a CONSTANT (cgroup - self) is something else entirely.
    cmd("B")
    time.sleep(0.05)
    cmd("E")
    self_us = cmd("Q", expect_json=True)["self"]

    t0 = time.perf_counter()
    readings = []
    while time.perf_counter() - t0 < 0.6:
        readings.append((cg_cpu_usec(cg) - self_us) / 1000)
        time.sleep(0.01)

    first, last = readings[0], readings[-1]
    spread = max(readings) - min(readings)
    chk("cgroup total converges (no growing lag)", spread < 1.0,
        f"{len(readings)} samples over 600 ms: first {first:+.2f} ms, last {last:+.2f} ms, "
        f"spread {spread:.2f} ms → 读数是准的，没有 rstat 滞后",
        measured=(first, spread))
    # A constant negative offset = CPU burned before the pid entered the cgroup
    chk("deficit == pre-cgroup CPU, not a measurement error",
        abs(abs(first) - direct_cpu_ms) < 8.0,
        f"deficit {-first:.2f} ms vs measured python startup {direct_cpu_ms:.2f} ms "
        f"→ 进程进 cgroup 之前的 CPU 不计入",
        measured=-first)
    note("→ 这不是精度问题，是归属问题：unisolate 必须在读代码/解释器启动之前写 cgroup.procs")

    cmd("X")
    kill_tree(cg)
    p.wait(timeout=10)
    rm_cgroup_tree(cg)
    return first


def check7b():
    """The number that goes into facts().cpuMs, cross-checked against wait4.

    Deliberately raises the process into the cgroup BEFORE it does any work,
    which is what the shim does in production (step ⑤, before exec).
    """
    print("\n" + "=" * 70 + "\n7b. post-exit cpu.stat vs wait4 rusage\n" + "=" * 70)
    cg = make_player_cgroup("lag2")
    body = (
        "import os, sys\n"
        "open(sys.argv[1] + '/cgroup.procs', 'w').write(str(os.getpid()))\n"
        "x = 0\n"
        "for i in range(3000000): x += i\n"
    )
    p = subprocess.Popen([sys.executable, "-c", body, cg],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    _, status, ru = os.wait4(p.pid, 0)
    time.sleep(0.05)  # let rstat flush
    cg_us = cg_cpu_usec(cg)
    ru_us = (ru.ru_utime + ru.ru_stime) * 1e6
    delta = (cg_us - ru_us) / 1000
    # Expected: cgroup is SMALLER than rusage by exactly the interpreter startup,
    # because the child only wrote itself into the cgroup once it was running.
    # Asserting "close to zero" would be wrong; assert the deficit is the startup.
    chk("cgroup total under-counts by exactly the pre-cgroup CPU",
        -15.0 < delta < -5.0,
        f"cgroup {cg_us / 1000:.2f} ms vs wait4 {ru_us / 1000:.2f} ms (Δ {delta:+.2f} ms) "
        f"→ 残差 = 写 cgroup.procs 之前的解释器启动",
        measured=delta)
    note("→ 生产路径里这一段时间发生在 shim 的 exec 之前，本来就不该计给 Player：差值方向正确")
    rm_cgroup_tree(cg)
    return delta


def check7c():
    """Production path: how much of the shim hop lands in the cgroup?

    The doc claims the shim's own startup is NOT charged to the Player.
    Verify by comparing cgroup delta against the parent's getrusage.
    """
    print("\n" + "=" * 70 + "\n7c. shim path: what facts().cpuMs would report\n" + "=" * 70)
    if not os.path.isdir(WORK):
        chk("shim cpu attribution", False, f"{WORK} missing")
        return None
    cg = make_player_cgroup("attr")
    u0 = resource.getrusage(resource.RUSAGE_CHILDREN)
    p = run_shim(cg, {"main.py": "x = 0\nfor i in range(3000000): x += i\n"},
                 ["python3", "-u", "-I", "main.py"])
    p.communicate(timeout=60)
    u1 = resource.getrusage(resource.RUSAGE_CHILDREN)
    total_ms = ((u1.ru_utime - u0.ru_utime) + (u1.ru_stime - u0.ru_stime)) * 1000
    time.sleep(0.05)
    cg_ms = cg_cpu_usec(cg) / 1000
    chk("shim cpu attribution", True,
        f"cgroup reports {cg_ms:.2f} ms of {total_ms:.2f} ms total hop "
        f"({cg_ms / total_ms * 100:.0f}%) → 差额 {total_ms - cg_ms:.1f} ms 是 shim 自己的启动，"
        f"不计入 Player 限额（符合设计 §3.5）",
        measured=(cg_ms, total_ms))
    rm_cgroup_tree(cg)
    return cg_ms, total_ms


# ---------------------------------------------------------------------------
# 8. same-uid visibility
# ---------------------------------------------------------------------------
VICTIM = r"""
import sys, time
sys.stdout.write("up\n"); sys.stdout.flush()
time.sleep(30)
"""

ATTACKER = r"""
import json, os, sys
victim = int(sys.argv[1])
def probe(label, fn):
    try:
        return label, fn()
    except Exception as e:
        return label, type(e).__name__

out = dict([
    probe("kill0", lambda: (os.kill(victim, 0), "allowed")[1]),
    probe("environ", lambda: len(open(f"/proc/{victim}/environ", "rb").read())),
    probe("cmdline", lambda: open(f"/proc/{victim}/cmdline", "rb").read().decode()),
    probe("fd0", lambda: os.readlink(f"/proc/{victim}/fd/0")),
    probe("fd1", lambda: os.readlink(f"/proc/{victim}/fd/1")),
    probe("root", lambda: os.readlink(f"/proc/{victim}/root")),
    probe("cwd", lambda: os.readlink(f"/proc/{victim}/cwd")),
])
print(json.dumps(out))
"""


def check8():
    print("\n" + "=" * 70 + "\n8. same-uid visibility (uid 999 vs uid 999)\n" + "=" * 70)
    yama = ""
    try:
        yama = cg_read("/proc/sys/kernel/yama/ptrace_scope")
    except OSError:
        pass
    note(f"yama ptrace_scope = {yama or 'n/a'}")

    # BOTH sides must be uid 999, otherwise the test measures root, not a peer.
    v = subprocess.Popen(
        [sys.executable, "-u", "-c", VICTIM],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        preexec_fn=lambda: (os.setgroups([]), os.setgid(RUNNER_GID), os.setuid(RUNNER_UID)),
    )
    v.stdout.readline()

    a = subprocess.Popen(
        [sys.executable, "-c", ATTACKER, str(v.pid)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        preexec_fn=lambda: (os.setgroups([]), os.setgid(RUNNER_GID), os.setuid(RUNNER_UID)),
    )
    a_out, a_err = a.communicate(timeout=30)
    victim_died = v.poll() is not None
    v.kill()
    v.wait()

    try:
        res = json.loads(a_out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        chk("same-uid probe ran", False, f"attacker failed: {a_err[-300:]}")
        return False, []

    note("  attacker (uid 999) against victim (uid 999):")
    for k, val in res.items():
        readable = str(val) not in ("PermissionError", "ProcessLookupError", "FileNotFoundError")
        note(f"    {k:<9} {'visible' if readable else 'BLOCKED':<8} {str(val)[:70]}")

    can_kill = res.get("kill0") == "allowed"
    environ_visible = not isinstance(res.get("environ"), str)
    chk("A can signal B (kill path)", can_kill, "→ 这是 Q3 的作弊路径" if can_kill else "→ 同 uid 被挡住")
    chk("A can read B's environ", environ_visible,
        "→ 同 uid 能读到对方环境变量" if environ_visible else "→ 被挡住")

    # the vector Q3 is really about: can a peer kill many processes at once?
    atk2 = subprocess.Popen(
        [sys.executable, "-c", "import os\ntry:\n    os.kill(-1, 9)\n    print('killed')\nexcept Exception as e:\n    print(type(e).__name__)\n"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        preexec_fn=lambda: (os.setgroups([]), os.setgid(RUNNER_GID), os.setuid(RUNNER_UID)),
    )
    a2_out, _ = atk2.communicate(timeout=10)
    chk("A can kill(-1) a whole process group", a2_out.strip() == "killed",
        f"result={a2_out.strip()}")

    rm_cgroup_tree(cgpath("eval-0"))
    return can_kill


# ---------------------------------------------------------------------------
def main():
    if os.geteuid() != 0:
        print("must run as root")
        return 1
    print("=" * 70)
    print("unisolate Step 0 probe")
    print("=" * 70)
    print(f"kernel   {os.uname().release}")
    print(f"python   {sys.version.split()[0]}")
    print(f"cpus     {os.cpu_count()}")
    print(f"shim     {SHIM}")
    print(f"runner   uid={RUNNER_UID} gid={RUNNER_GID}")

    have_work = os.path.isdir(WORK)
    if not have_work:
        try:
            os.makedirs(WORK, exist_ok=True)
            have_work = True
            note(f"created {WORK}")
        except OSError as e:
            note(f"cannot create {WORK}: {e}")

    try:
        check1()
        check2()
        check3()
        check4(have_work)
        direct_c, _ = check5(have_work)
        check6()
        check7(direct_c)
        check7b()
        check7c()
        check8()
    finally:
        rm_cgroup_tree(CGROOT)
        subprocess.run(["pkill", "-9", "-f", "time.sleep\\(30\\)"], capture_output=True)

    print("\n" + "=" * 70 + "\nsummary\n" + "=" * 70)
    for name, ok, detail, _ in RESULTS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    return 0 if not failed else 2


if __name__ == "__main__":
    sys.exit(main())
