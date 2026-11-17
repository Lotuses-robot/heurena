"""spawn(): start a child in a cage and hand back something to talk to.

The only public entry point besides prepare(). Everything a caller needs is
on the returned Handle; everything about how the cage is built stays here.

The order of operations is the whole safety argument, so it is written out
once and never reordered:

    1  validate limits          -- fail before touching the machine
    2  borrow a uid             -- a slot, or a clean error
    3  create the leaf cgroup   -- this is the handle to the whole tree
    4  apply limits             -- before the child exists, so it cannot
                                   allocate its way past a limit that arrives
                                   late
    5  start the shim           -- root does the six steps, then execs
    6  hand over the spec       -- code goes through a pipe, never argv
    7  start the supervisor     -- before returning, or a fast child could
                                   finish while nothing was watching
    8  return the Handle

If anything between 2 and 7 fails, everything acquired so far is released.
The Handle is only returned once the child is running and supervised -- a
caller never holds a half-built sandbox.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import threading

from . import cgroup
from .config import CGROUP_ROOT, READ_CHUNK_BYTES, SHIM_PATH, STDERR_TAIL_BYTES
from .errors import ChildGone, SpawnError
from .facts import Facts, ReadResult, Status
from .supervisor import Supervisor


# --- limits ----------------------------------------------------------------


def _validate_limits(limits: dict) -> dict:
    """Check the limits before anything is created.

    wallMs and memMb are required, cpuMs and procLimit are optional. The
    asymmetry is not taste: a child that only sleeps burns no CPU, so a CPU
    limit can never fire and the wall clock is the only thing that will ever
    end it. Memory is required for the same reason in a different direction --
    an unbounded child can exhaust the host before any clock matters.
    """
    if not isinstance(limits, dict):
        raise ValueError(f"limits must be a dict, got {type(limits).__name__}")

    missing = [k for k in ("wallMs", "memMb") if k not in limits]
    if missing:
        raise ValueError(
            f"limits missing required key(s): {', '.join(missing)}. "
            f"wallMs is the only limit that can stop a child that does nothing; "
            f"memMb is the only one that can stop a child that allocates without bound")

    out = {}
    for key in ("wallMs", "cpuMs"):
        if key in limits and limits[key] is not None:
            value = limits[key]
            if not isinstance(value, int) or value <= 0:
                raise ValueError(f"limits[{key!r}] must be a positive int, got {value!r}")
            out[key] = value
        else:
            out[key] = None

    for key in ("memMb", "procLimit"):
        if key in limits and limits[key] is not None:
            value = limits[key]
            if not isinstance(value, int) or value <= 0:
                raise ValueError(f"limits[{key!r}] must be a positive int, got {value!r}")
            out[key] = value
        else:
            out[key] = None

    if out["memMb"] is None:
        raise ValueError("limits['memMb'] is required")
    return out


# --- the handle ------------------------------------------------------------


class Handle:
    """A running child: pipes to talk on, facts when it is over.

    Not thread-safe for concurrent reads from several threads: stdout is one
    stream and splitting it is the caller's problem if they want it. Reads
    from one thread while another calls wait() are fine.

    Must be closed. A Handle that is garbage collected without close() leaks
    a supervisor thread and a cgroup -- documented, not papered over, because
    a finalizer that kills processes at unpredictable times is worse than a
    clear rule.
    """

    def __init__(self, *, proc, leaf, slot, supervisor, pool, stdin_w, stdout_r,
                 stderr_r, stderr_thread, stderr_state, stderr_queue, stderr_lock):
        self._proc = proc
        self._leaf = leaf
        self._slot = slot
        self._supervisor = supervisor
        self._pool = pool

        self._stdin_w = stdin_w
        self._stdout_r = stdout_r
        self._stderr_r = stderr_r
        self._stderr_thread = stderr_thread
        self._stderr_state = stderr_state
        self._stderr_queue = stderr_queue
        self._stderr_lock = stderr_lock

        self._closed = False
        self._closed_while_running = False
        """True when close() had to kill a live child. See wait()."""
        self._lock = threading.Lock()
        self._stdout_eof = False

    # --- talking ----------------------------------------------------------

    def write(self, data: bytes) -> None:
        """Send bytes to the child's stdin. Blocks until they are accepted.

        No timeout (architecture doc §2.2a). A child that never reads blocks
        this call until the child dies -- and the child always dies, because
        wallMs is mandatory. The alternative, a partial write, would leave
        the caller tracking how many bytes went through.

        Raises ChildGone when the pipe has no reader left.
        """
        if isinstance(data, str):
            raise TypeError("write() takes bytes; encode text explicitly")
        try:
            os.write(self._stdin_w, data)
        except BrokenPipeError as e:
            raise ChildGone("the child is no longer reading stdin") from e
        except OSError as e:
            raise ChildGone(f"stdin is closed: {e}") from e

    def read(self, max_bytes: int = READ_CHUNK_BYTES) -> ReadResult:
        """Read from the child's stdout. Blocks until data or end of stream.

        Returns as soon as anything is available -- this is a pipe read, not
        a "read exactly max_bytes". eof means every writer is gone, which
        includes the child and anything it forked.

        max_bytes must be at least 1. A zero or negative value used to reach
        os.read(), which either returns b"" (indistinguishable from EOF, so
        the stream was marked finished and every later read returned eof --
        data lost permanently) or raises EINVAL (which the handler reported
        as ChildGone, blaming the child for the caller's argument). Both are
        argument errors and are now raised as such, before any state is
        touched.

        The guarantee that this returns at all rests on fd hygiene: the
        parent closes its copy of the write end at spawn, and the child's
        whole tree is killed by the supervisor, so the write end is always
        closed eventually.
        """
        if not isinstance(max_bytes, int) or isinstance(max_bytes, bool):
            raise TypeError(f"max_bytes must be an int, got {type(max_bytes).__name__}")
        if max_bytes < 1:
            raise ValueError(f"max_bytes must be at least 1, got {max_bytes}")

        if self._stdout_eof:
            return ReadResult(b"", True)
        try:
            ready, _, _ = select.select([self._stdout_r], [], [], None)
        except (OSError, ValueError) as e:
            raise ChildGone(f"stdout is closed: {e}") from e
        if not ready:
            return ReadResult(b"", False)

        try:
            chunk = os.read(self._stdout_r, max_bytes)
        except OSError as e:
            raise ChildGone(f"stdout is closed: {e}") from e

        if not chunk:
            self._stdout_eof = True
            return ReadResult(b"", True)
        return ReadResult(chunk, False)

    def close_stdin(self) -> None:
        """Tell the child there is no more input. Safe to call twice."""
        with self._lock:
            if self._stdin_w >= 0:
                try:
                    os.close(self._stdin_w)
                except OSError:
                    pass
                self._stdin_w = -1

    def fileno(self) -> int:
        """The stdout read fd, for a caller that wants its own deadline.

        Read-only by contract, not by enforcement -- closing or reading it
        behind the Handle's back will confuse read(). The alternative was a
        timeout parameter on read(), which would have put a second
        termination mechanism next to the limits.
        """
        return self._stdout_r

    # --- ending -----------------------------------------------------------

    def poll(self) -> Facts | None:
        """Facts if the child has ended, None if it is still running.

        After close() this returns None, not the facts from before closing.
        The Handle no longer describes a live child, and the caller already
        had its chance to read the verdict -- wait() before close() is the
        documented order. Returning the old facts would suggest the object is
        still usable.
        """
        if self._closed:
            return None
        if not self._supervisor.finished:
            return None
        return self._facts()

    def wait(self) -> Facts:
        """Block until the child has ended, then report what happened.

        Blocks for as long as the child runs -- there is no timeout, for the
        same reason read() has none (architecture doc §2.2a): the child's own
        limits guarantee it ends, so waiting cannot hang. wallMs is mandatory,
        the supervisor thread always fires at that deadline, and a child that
        is already gone returns immediately.

        A previous version reused the supervisor's REAP_TIMEOUT_S here, which
        made this "wait up to five seconds and then raise". That is the wrong
        contract in a way that is easy to miss: every test child died quickly,
        so the line was never crossed, while any real caller running a child
        for more than five seconds got a RuntimeError from the most natural
        call in the API.

        The supervisor's death is detected by its own thread; this waits for
        that thread rather than reaping, because only one thread may reap.

        The wait is unbounded, and that is only safe because the supervisor
        thread is guaranteed to release it: its finally block sets the event,
        and that block is itself guarded (see Supervisor._run). The check
        below costs one is_alive() on a thread that has already signalled and
        turns a hypothetical hang into a clear error -- a caller blocked
        forever with no way to find out why is the worst failure mode this
        API can have.
        """
        self._supervisor.finish(timeout=None)
        if not self._supervisor.finished:
            # Reachable only if the thread vanished without setting the event,
            # which _run's guarded finally should make impossible.
            raise RuntimeError(
                f"supervisor for pid {self._proc.pid} ended without recording "
                f"an outcome; this is a unisolate bug")

        if self._closed and self._closed_while_running:
            # close() killed the child, so the KILLED verdict describes what
            # close() did, not what the child did. Handing it back would let a
            # caller who forgot to wait before closing believe its child ended
            # normally. Say what actually happened instead.
            raise RuntimeError(
                "the child was killed by close(); its verdict belongs to "
                "close(), not to the caller. Call wait() before close().")
        return self._facts()

    def kill(self) -> None:
        """End the child and everything it started, now."""
        self._supervisor.kill(Status.KILLED, "killed by caller")
        self.close_stdin()

    def _facts(self) -> Facts:
        status = self._supervisor.reason or Status.INTERNAL_ERROR
        detail = self._supervisor.detail

        exit_code = signal = None
        if status in (Status.OK, Status.NONZERO_EXIT):
            exit_code = 0 if status is Status.OK else _code_from(detail)
        elif status is Status.SIGNALED:
            signal = _signal_from(detail)

        self._stderr_thread.join(timeout=2.0)

        return Facts(
            status=status,
            wall_ms=self._supervisor.wall_ms,
            cpu_ms=_ms(cgroup.read_cpu_usec(self._leaf)),
            mem_peak_kb=cgroup.read_mem_peak_kb(self._leaf),
            exit_code=exit_code,
            signal=signal,
            stderr_tail=self._stderr_bytes(),
            reason=detail,
        )

    def stderr_stream(self) -> bytes:
        """Everything the child has written to stderr since the last call.

        This is the forwarding path: a caller that wants diagnostics as they
        happen drains this on its own schedule. Facts.stderr_tail is the
        separate post-mortem copy and is never consumed by draining here --
        the two exist for different readers.

        Returns b"" when nothing new has arrived. Never blocks: stderr is
        diagnostic and must not become something a caller can stall on.

        Bounded: a caller that drains less often than the child writes loses
        the oldest bytes. The alternative is unbounded memory for output that
        nobody asked to keep.
        """
        with self._stderr_lock:
            data = self._stderr_queue[0]
            self._stderr_queue[0] = b""
            return data

    def _stderr_bytes(self) -> bytes:
        with self._stderr_lock:
            return self._stderr_state[0]

    # --- teardown ---------------------------------------------------------

    def close(self) -> None:
        """Kill if still running, reap, remove the cgroup, return the uid.

        Idempotent. Called from a with-block exit or by hand; the Handle is
        unusable afterwards.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True

        self.close_stdin()

        if not self._supervisor.finished:
            self._closed_while_running = True
            self._supervisor.kill(Status.KILLED, "closed while still running")
        self._supervisor.finish()
        self._supervisor.join()

        self._stderr_thread.join(timeout=2.0)

        cgroup.kill(self._leaf)
        cgroup.remove(self._leaf)

        for fd in (self._stdout_r, self._stderr_r):
            try:
                os.close(fd)
            except OSError:
                pass

        self._pool.release(self._slot)

    def __enter__(self) -> "Handle":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def _ms(usec: int | None) -> float | None:
    return None if usec is None else usec / 1000.0


def _code_from(detail: str) -> int | None:
    try:
        return int(detail.split()[-1])
    except (ValueError, IndexError):
        return None


def _signal_from(detail: str) -> int | None:
    import signal as _signal
    try:
        return _signal.Signals[detail.split()[-1]].value
    except (KeyError, IndexError):
        return None


# --- spawn -----------------------------------------------------------------


def spawn(files: dict[str, str], command: list[str], limits: dict, *,
          cgroup_parent: str = CGROUP_ROOT) -> Handle:
    """Start a child in a cage.

    files           name -> content, written into the child's private work
                    dir. Flat names only; the child reads them, never execs
                    them.
    command         argv, exec'd inside the cage. command[0] is resolved
                    against the child's PATH, not yours.
    limits          wallMs and memMb required; cpuMs and procLimit optional.
    cgroup_parent   where to create the child's cgroup. Defaults to
                    unisolate's own root; a caller managing its own tree
                    passes the parent it already owns (which is also how a
                    per-evaluation memory budget is applied -- inherited from
                    above).

    Returns a Handle. The child is already running and already supervised when
    this returns; there is no "starting" state for the caller to handle.
    """
    if not isinstance(files, dict):
        raise ValueError(f"files must be a dict of name -> str, got {type(files).__name__}")
    for name, content in files.items():
        if not isinstance(name, str) or not isinstance(content, str):
            raise ValueError("files must map str to str")
    if not command or not isinstance(command, list):
        raise ValueError("command must be a non-empty list")

    checked = _validate_limits(limits)

    # First use builds the pool, the work dir and the cgroup root. Calling the
    # public prepare() rather than the pieces keeps one definition of "ready":
    # a root that exists but has no controllers is not ready, and duplicating
    # which of the three must happen is how that gets forgotten.
    from . import prepare as _prepare
    _prepare()

    from . import _watchdog_host, pool as _pool

    slot = _pool.borrow()
    name, uid, gid = slot
    leaf = None
    proc = None
    supervisor = None
    opened = []

    try:
        # Children live under <parent>/host-<token>/, one subtree per host
        # process, so the watchdog can kill exactly this process's children
        # without touching a sibling process's -- or the caller's evaluation
        # cgroup, which may be where the memory budget lives.
        host = _watchdog_host.ensure_subtree(cgroup_parent)
        _watchdog_host.ensure(host)
        leaf = cgroup.create_leaf(host, cgroup.LEAF_PREFIX + _leaf_name())
        cgroup.apply_limits(leaf, mem_mb=checked["memMb"], proc_limit=checked["procLimit"])

        stdin_r, stdin_w = os.pipe()
        stdout_r, stdout_w = os.pipe()
        stderr_r, stderr_w = os.pipe()
        spec_r, spec_w = os.pipe()
        err_r, err_w = os.pipe()
        opened += [stdin_w, stdout_r, stderr_r]

        try:
            proc = subprocess.Popen(
                [sys.executable, "-S", "-B", SHIM_PATH,
                 str(spec_r), str(err_w), str(uid), str(gid), leaf, "--"] + command,
                stdin=stdin_r, stdout=stdout_w, stderr=stderr_w,
                pass_fds=(spec_r, err_w), close_fds=True)
        finally:
            # The parent's copies of the child's ends MUST go, or eof never
            # arrives and every read blocks until the wall clock (measured:
            # 29 s of select() on a pipe whose write end we still held).
            for fd in (stdin_r, stdout_w, stderr_w, spec_r, err_w):
                try:
                    os.close(fd)
                except OSError:
                    pass

        os.write(spec_w, json.dumps({"files": files}).encode())
        os.close(spec_w)

        setup_error = os.read(err_r, 65536)
        os.close(err_r)
        if setup_error:
            raise SpawnError("setup_failed", _format_setup_error(setup_error))

        supervisor = Supervisor(proc.pid, leaf,
                                cpu_ms=checked["cpuMs"], wall_ms=checked["wallMs"])
        supervisor.start()

        stderr_thread, stderr_state, stderr_queue, stderr_lock = _start_stderr_reader(stderr_r)

        return Handle(proc=proc, leaf=leaf, slot=slot, supervisor=supervisor,
                      pool=_pool, stdin_w=stdin_w, stdout_r=stdout_r,
                      stderr_r=stderr_r, stderr_thread=stderr_thread,
                      stderr_state=stderr_state, stderr_queue=stderr_queue,
                      stderr_lock=stderr_lock)

    except BaseException:
        for fd in opened:
            try:
                os.close(fd)
            except OSError:
                pass
        if supervisor is not None:
            supervisor.finish()
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if leaf is not None:
            cgroup.kill(leaf)
            cgroup.remove(leaf)
        _pool.release(slot)
        raise


def _leaf_name() -> str:
    import itertools
    counter = getattr(_leaf_name, "_counter", None)
    if counter is None:
        counter = itertools.count(1)
        _leaf_name._counter = counter
    return f"{os.getpid()}-{next(counter)}"


def _format_setup_error(raw: bytes) -> str:
    """Turn the shim's structured report into one readable line."""
    try:
        entry = json.loads(raw.decode().strip().splitlines()[-1])
        return f"{entry.get('step', '?')}: {entry.get('detail', '')}"
    except (ValueError, IndexError, UnicodeDecodeError):
        return raw.decode(errors="replace").strip()[:500]


def _start_stderr_reader(fd: int):
    """Drain stderr in the background, keeping a tail and a drainable queue.

    Two jobs. The pipe must be drained or the child blocks writing
    diagnostics that nobody asked for. And the bytes are worth keeping twice
    over:

      tail   the last STDERR_TAIL_BYTES, never consumed, for Facts
      queue  what has arrived since the caller last drained it, for
             Handle.stderr_stream()

    They are separate on purpose. A caller that forwards stderr as it arrives
    would otherwise empty the tail before anyone could read it in the
    post-mortem, and the post-mortem is exactly when the tail matters.
    """
    state = [b""]           # rollover tail, never consumed
    queue = [b""]           # pending for stderr_stream(), consumed by draining
    lock = threading.Lock()

    def drain():
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                return
            if not chunk:
                return
            with lock:
                state[0] = (state[0] + chunk)[-STDERR_TAIL_BYTES:]
                # The queue is bounded too: a caller that never drains must
                # not turn stderr into unbounded memory.
                queue[0] = (queue[0] + chunk)[-STDERR_TAIL_BYTES:]

    thread = threading.Thread(target=drain, name="unisolate-stderr", daemon=True)
    thread.start()
    return thread, state, queue, lock