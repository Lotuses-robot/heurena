"""What happened to a child, and what it cost.

The vocabulary of the exit path. A caller reads one Facts object and learns
how the child ended and what it used -- never a raw signal number to decode,
never a mix of "returncode == -9 might be three different things".

Two distinctions this file exists to make:

  A signal death is not automatically the child's fault. SIGKILL can come
  from the memory limit, from the wall clock, from the caller's own kill(),
  or from outside the sandbox. Only the layer that did the killing knows
  which, so the reason travels with the facts instead of being inferred
  afterwards from usage numbers (a child killed while asleep uses no CPU and
  no memory, which looks like nothing happened at all).

  A child that exits 0 has not necessarily succeeded at anything. unisolate
  does not know what success means; it reports OK, which means "ended on its
  own with no limit triggered", and nothing more.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass


class Status(str, enum.Enum):
    """How the child stopped.

    Derived from four sources, checked in this order -- the order matters for
    a death that could be explained two ways:

      1. what unisolate itself did (a limit, or the caller's kill())
      2. what the kernel did (the OOM killer)
      3. the exit status the child produced
    """

    OK = "ok"
    """Exited on its own with status 0. Says nothing about correctness."""

    CPU_EXCEEDED = "cpu_exceeded"
    """unisolate killed it after cpuMs of CPU time was observed."""

    WALL_EXCEEDED = "wall_exceeded"
    """unisolate killed it after wallMs of elapsed time."""

    MEM_EXCEEDED = "mem_exceeded"
    """The kernel OOM-killed it inside this cgroup."""

    KILLED = "killed"
    """The caller called kill()."""

    NONZERO_EXIT = "nonzero_exit"
    """Exited on its own with a status other than 0."""

    SIGNALED = "signaled"
    """Died from a signal nobody here sent -- a segfault, an external kill."""

    INTERNAL_ERROR = "internal_error"
    """unisolate could not determine what happened. A bug, not a verdict."""


@dataclass(frozen=True)
class Facts:
    """The post-mortem: how it ended, how long it ran, what it used.

    Frozen because these are observations of something that has already
    happened. There is no way to change history, and a mutable record invites
    code that tries.

    cpu_ms can exceed the limit: the limit is enforced by observing
    usage_usec and killing, so the final reading is always a little past it
    (measured overshoot 8-13 ms). Reporting the true number rather than
    clamping to the limit is the honest choice -- a caller that wants "at
    most cpuMs" should read the limit it set, not this field.
    """

    status: Status
    wall_ms: float
    cpu_ms: float | None
    mem_peak_kb: int | None
    exit_code: int | None
    signal: int | None
    stderr_tail: bytes
    reason: str
    """"Human-readable explanation. Not for branching -- that is `status`."""

    @property
    def ok(self) -> bool:
        return self.status is Status.OK

    def describe(self) -> str:
        parts = [f"{self.status.value} after {self.wall_ms:.0f} ms"]
        if self.cpu_ms is not None:
            parts.append(f"cpu {self.cpu_ms:.0f} ms")
        if self.mem_peak_kb is not None:
            parts.append(f"peak {self.mem_peak_kb // 1024} MiB")
        if self.exit_code is not None:
            parts.append(f"exit {self.exit_code}")
        if self.signal is not None:
            parts.append(f"signal {self.signal}")
        return ", ".join(parts)


@dataclass(frozen=True)
class ReadResult:
    """One read from the child's stdout.

    Two outcomes, never three. There is no `timed_out` field because reads
    have no deadline (architecture doc §2.2a): a read returns when there is
    data or when the stream is over, and the stream is over when the child
    and every descendant are gone. A caller that wants its own deadline
    applies it with select() on fileno().

    data may be non-empty AND eof: the last bytes arrive, then the writer
    closes. Dropping either half would lose information.
    """

    data: bytes
    eof: bool

    def __bool__(self) -> bool:
        return bool(self.data) or self.eof