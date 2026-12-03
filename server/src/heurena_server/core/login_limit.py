"""Login attempts per client, in memory.

**What this defends against and what it does not.** A password list tried
against one account is stopped here. A slow distributed attempt is not: the
counter is per address, and an attacker with many addresses has many counters.
The thing that actually makes offline guessing expensive is `scrypt` in
`accounts.py` -- this is the cheap gate in front of it so that the expensive
part is not the thing being used as the weapon.

**In memory, not in the database.** A restart clears the counters, which is
fine: a restart already drops every connection an attacker had, and writing
to SQLite on every failed login would put the write lock on the hot path of
the one endpoint under attack. If this ever needs to survive a restart, that
is a different mechanism (a reverse proxy's limit, or a shared store), not
this one.

**Per IP, not per username.** Locking a username lets anyone deny a specific
person their account by failing on purpose. See `config.login_attempts`.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class _Record:
    #: Timestamps of attempts inside the current window.
    attempts: list[float] = field(default_factory=list)
    #: When a block (if any) ends. 0 means not blocked.
    blocked_until: float = 0.0


class LoginLimiter:
    """Counts attempts per key and refuses once the allowance is used up.

    Two separate limits, both intentional:

    * a **window**: at most `attempts` attempts per `window_seconds`
    * a **block**: once that is exceeded, the key is refused outright for
      `block_seconds`

    Without the block, a client over the limit would be refused and then
    allowed again the moment the oldest attempt aged out -- an attacker
    pacing at exactly the limit would never be slowed. The block is what
    makes exceeding it cost something.
    """

    def __init__(self, *, attempts: int, window_seconds: int,
                 block_seconds: int) -> None:
        self._attempts = attempts
        self._window = window_seconds
        self._block = block_seconds
        self._records: dict[str, _Record] = {}
        self._lock = threading.Lock()

    def _now(self) -> float:
        return time.monotonic()

    def retry_after(self, key: str) -> int | None:
        """Seconds until this key may try again, or None if it may try now.

        Called before checking the password, so a blocked client never costs
        a `scrypt` verification.
        """
        now = self._now()
        with self._lock:
            record = self._records.get(key)
            if record is None:
                return None
            if record.blocked_until > now:
                return max(1, int(record.blocked_until - now))
            return None

    def record_failure(self, key: str) -> None:
        """Note one failed attempt, and block if that used up the allowance."""
        now = self._now()
        with self._lock:
            record = self._records.setdefault(key, _Record())
            cutoff = now - self._window
            record.attempts = [t for t in record.attempts if t > cutoff]
            record.attempts.append(now)
            if len(record.attempts) >= self._attempts:
                record.blocked_until = now + self._block
                record.attempts.clear()

    def record_success(self, key: str) -> None:
        """A correct password clears the count for this key.

        Only failures are evidence of an attack. Someone who mistyped twice
        and then got it right should not carry those two attempts forward.
        """
        with self._lock:
            self._records.pop(key, None)

    def sweep(self) -> None:
        """Drop keys with nothing live left, so the dict cannot grow forever.

        Called from the scheduler. An entry is dead when it is neither blocked
        nor holding any attempt inside the window.
        """
        now = self._now()
        cutoff = now - self._window
        with self._lock:
            for key in list(self._records):
                record = self._records[key]
                if record.blocked_until > now:
                    continue
                if any(t > cutoff for t in record.attempts):
                    continue
                del self._records[key]

    def size(self) -> int:
        """How many keys are being tracked. For tests and diagnostics."""
        with self._lock:
            return len(self._records)