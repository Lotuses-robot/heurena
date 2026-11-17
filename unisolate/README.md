# unisolate

Run untrusted code in a cage. Give it code and limits; it gives back how the
process ended and what it used.

```python
import unisolate

with unisolate.spawn(
    files={"main.py": "print('hello from the cage')"},
    command=["python3", "-u", "-I", "main.py"],
    limits={"wallMs": 5000, "memMb": 64},
) as h:
    print(h.read().data)        # b'hello from the cage\n'
    facts = h.wait()

print(facts.status)             # Status.OK
```

It does not know what the code is for, whether it won, or what a good score
is. Those are the caller's business.

---

## What it actually guarantees

| | |
|---|---|
| **Isolation** | The child cannot see `/mnt`, `/root`, `/home`, `/tmp`, `/dev/shm`; has its own network, mount and IPC namespaces; runs as a uid nothing else uses; gets a fixed 4-variable environment. |
| **Limits** | Memory and process count are enforced by the kernel. CPU and wall clock are enforced by a supervisor thread that polls and kills. |
| **Attribution** | Seven statuses covering every way a child can end, plus `INTERNAL_ERROR` for "unisolate could not tell". A SIGKILL from the memory limit is `mem_exceeded`, not `signaled`. |
| **Survival** | If your process dies -- SIGKILL, crash, OOM -- the children die too, within a fraction of a second. |
| **Hygiene** | Every child gets a fresh cgroup and a borrowed uid; both come back. |

What it does **not** protect against: reading world-readable files like
`/etc/passwd`, side channels, kernel exploits, or a caller who deliberately
passes `uid=0` to the shim (that is refused). It is built to stop accidents
and casual cheating, not a determined attacker with local access.

---

## Requirements

- Linux with **cgroup v2** (WSL2 works; that is where this was developed)
- **root** -- `unshare`, `mount`, cgroupfs and `setuid` all need it
- Python 3.10+
- Installed on a **native filesystem**, never `/mnt/*` (9p costs 4x per
  spawn: measured 89 ms vs 22 ms)

## Install

```bash
sudo ./install.sh
sudo unisolate-check      # read-only: reports whether this host can do it
```

`install.sh` copies the package into the interpreter's site directory and
`unisolate-check` into `/usr/local/bin`. It refuses to install onto 9p.

Nothing else is created at install time. The uid pool, the work dir and the
cgroup root are built on first spawn, because cgroupfs does not survive a
reboot and a setup step users must remember is a setup step users forget.

Re-run `install.sh` after editing anything under `src/` -- in particular
`shim.py`, which is read from the installed copy on every spawn.

---

## API

### `spawn(files, command, limits, *, cgroup_parent=CGROUP_ROOT) -> Handle`

The child is **already running and already supervised** when this returns.
There is no starting state to handle.

| argument | |
|---|---|
| `files` | `dict[str, str]`, name -> content, written into the child's private work dir. Flat names only; the child reads them, never execs them. |
| `command` | `list[str]`, exec'd inside the cage. `command[0]` is resolved against the **child's** `PATH`, not yours. |
| `limits` | see below |
| `cgroup_parent` | where to put the child's cgroup. Pass the group you own if you want a per-evaluation memory budget -- it is inherited from above. |

Raises `ValueError` for bad arguments before touching the machine, and
`SpawnError` if the cage could not be built (`reason` says why).

### Limits

| key | | |
|---|---|---|
| `wallMs` | **required** | The only limit that can stop a child which does nothing |
| `memMb` | **required** | The only limit that can stop a child which allocates without bound |
| `cpuMs` | optional | Cumulative CPU budget. `None` means unlimited |
| `procLimit` | optional | `pids.max`. `None` means unlimited |

The required ones are required for a reason, not for symmetry: a child stuck
in `sleep()` burns no CPU, so `cpuMs` can never fire.

### `Handle`

| | |
|---|---|
| `write(bytes)` | Send to the child's stdin. Blocks until accepted. Raises `ChildGone` if the child is no longer reading. |
| `read(max_bytes=65536)` | Read from stdout. Returns `ReadResult(data, eof)`. Blocks until data or end of stream. **No timeout** -- see below. |
| `stderr_stream()` | Everything written to stderr since the last call. Never blocks; drain on your own schedule. |
| `close_stdin()` | End of input. Safe to call twice. |
| `fileno()` | The stdout read fd, for a caller that wants its own deadline with `select`. |
| `poll()` | `Facts` if the child has ended, else `None`. |
| `wait()` | Block until the child ends, return `Facts`. No timeout: the child's own limits guarantee it ends. |
| `kill()` | End the child and everything it started, now. |
| `close()` | Kill if running, reap, remove the cgroup, return the uid. Idempotent. Also what `with` calls. |

A `Handle` must be closed. One that is garbage collected without `close()`
leaks a supervisor thread and a cgroup. There is no finalizer: a destructor
that kills processes at unpredictable times is worse than a clear rule.

### Read has no timeout, on purpose

```
if the child will not finish  ->  a LIMIT ends it
if the child ends             ->  its stdout closes, read returns eof
```

There is no third outcome. Termination is the limits' job; the API does not
carry a second mechanism for it. A caller that wants "this player is
thinking too long" applies its own deadline to `h.fileno()`. That is
application policy and belongs in the application.

### `Facts`

| field | |
|---|---|
| `status` | the verdict, one of the eight below |
| `wall_ms` | elapsed |
| `cpu_ms` | final reading. **Can exceed `cpuMs`** -- the limit is enforced by observation, so the last sample is a little past it (measured 4-10 ms) |
| `mem_peak_kb` | peak |
| `exit_code` / `signal` | whichever applies |
| `stderr_tail` | last 4 KiB of stderr (unisolate drains it so the child never blocks) |
| `reason` | human-readable. Branch on `status`, not this. |

**`Facts` describes the child, not the tree.** If the child forks and the
*grandchild* is OOM-killed while the child exits 0, the status is `OK` and
`mem_peak_kb` shows the whole tree's peak. That is not a gap: two different
questions, two different answers.

```python
h.wait().status                 # how THIS process ended
cgroup.oom_killed(h._leaf)      # did anything in the tree get OOM-killed
```

A caller that treats "the game is over" as "the tree is healthy" should check
the second one.

### Statuses

Seven describe a way a child ended; the eighth describes unisolate failing to
find out.

| status | meaning |
|---|---|
| `OK` | exited 0 on its own. Says nothing about correctness. |
| `NONZERO_EXIT` | exited on its own with a non-zero status |
| `CPU_EXCEEDED` | killed after `cpuMs` of CPU was observed |
| `WALL_EXCEEDED` | killed after `wallMs` elapsed |
| `MEM_EXCEEDED` | the kernel OOM-killed it inside this cgroup |
| `KILLED` | you called `kill()` |
| `SIGNALED` | died from a signal nobody here sent -- segfault, external kill |
| `INTERNAL_ERROR` | unisolate could not determine what happened. A bug. |

The first reason recorded wins and is never rewritten. Two limits firing
within a millisecond of each other still produce exactly one status.

---

## What a child sees

```
uid        a pool uid (60001-60016), never 0
gid        same number as the uid
cwd        /work
env        PATH, LANG, HOME, TMPDIR -- exactly four, never inherited
/work      private tmpfs, contains your files at 0444
/tmp       private empty tmpfs, writable
/mnt /root /home /dev/shm    masked (empty tmpfs, not sealed)
network    unreachable
/etc/passwd, /proc, /usr     visible
```

Your files are `0444` and are **not executable**. That is correct: an
interpreter reads them as arguments. `command=["/work/main.py"]` fails with
an explanation rather than a permission error.

The child's `PATH` is fixed. A program you can see but it cannot is not
runnable.

---

## Running two children of the same game

```python
from unisolate import cgroup

ev = cgroup.create_group("/sys/fs/cgroup/unisolate/my-eval")
cgroup.set_budget(ev, mem_mb=300)               # the game's budget

black = unisolate.spawn(..., cgroup_parent=ev)
white = unisolate.spawn(..., cgroup_parent=ev)
```

`set_budget` writes **two** files, and the second is the one that matters:

```
memory.max       300M
memory.swap.max  0        <- without this, the budget is not a budget
```

A child can exceed `memory.max` by swapping and never trip the OOM killer.
Measured here with a 96 MiB budget and a child asking for 300 MiB: without
`swap.max=0` it finished normally with `oom_kill 0`; with it, the kernel
killed it at ~90 MiB. A limit that looks enforced and is not is the worst
kind, so this is a helper rather than two lines in the README for you to
remember.

Both hold their own uid and their own cgroup, so neither can signal, read
`/proc/<other>/environ`, or inspect the other's pipes. Measured: `kill(-1)`
from one reaches only its own uid.

The budget is yours to choose and yours to interpret. unisolate does not set
`memory.oom.group`, does not decide who to blame when a budget is blown, and
does not retry. It puts each child in the group it was given and reports what
happened. **A budget a child can blow is a mistake one layer up.**

---

## When your process dies

Children do not outlive the process that started them, even under SIGKILL.
A watchdog process holds the read end of a pipe whose write end lives in your
fd table; when your whole process goes, the pipe closes and the watchdog
kills the subtree.

**One watchdog per `cgroup_parent`.** A process spawning under three
evaluation cgroups gets three watchdogs, each guarding its own subtree, each
signalled by its own pipe. There is no upper bound and no "first parent only"
special case.

Measured: 200 ms from `kill -9` to the children and their cgroups being gone,
with a sibling process's children untouched. Also measured with three
parents: all three children dead, no host subtree left behind.

A worker thread exiting does **not** trigger this, which is why
`PR_SET_PDEATHSIG` is not used -- it fires on parent *thread* death.

---

## Known limits

| | |
|---|---|
| Not multi-process | the uid pool's free list is per process; two processes both hand out slot 0. One consumer per host is the current assumption. |
| Not multi-language | `command` can be anything, but only `python3` is validated and supported |
| Not a security boundary against a determined attacker | no seccomp, no user namespace, no read restrictions on world-readable files |
| CPU limit is approximate | enforced by polling, so the overshoot is 4-10 ms |
| The pool is 16 | configurable with `UNISOLATE_POOL_SIZE`; running out is a clean `SpawnError`, never a hang |

---

## Files

| | |
|---|---|
| `src/unisolate/api.py` | `spawn()` and `Handle` |
| `src/unisolate/supervisor.py` | one thread per child; owns `waitpid` and the clock |
| `src/unisolate/shim.py` | runs as root, does six setup steps, then execs the child |
| `src/unisolate/watchdog.py` | dies with your process, takes the children along |
| `src/unisolate/cgroup.py` | build the tree, set limits, kill, read usage |
| `src/unisolate/uidpool.py` | 16 accounts, borrowed one per child |
| `docs/架构设计.md` | the design and every decision behind it |
| `docs/Step0-实测报告.md` | the measurements this is built on |

## Tests

```bash
sudo python3 -m unittest discover -s tests -v      # 182 tests
sudo python3 tests/run_shim_e2e.py                  # 38 end-to-end assertions
```

Everything runs against the real kernel. Nothing is mocked: the behaviours
worth testing here -- namespace semantics, cgroup limits, OOM attribution,
recursive kill -- are properties of the kernel, and a mock would only assert
that we believe what we wrote.
