"""Every tunable, in one place.

Nothing here is a magic number scattered through the code. Where a value came
from a decision, the ledger reference is beside it.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    #: How many matches may be running at once. v1 is one; the machinery does
    #: not assume it (docs/server-问题与决策 §闸门).
    max_concurrent_matches: int = 1

    #: S55. A key stays valid for the evaluation's wall clock plus this.
    key_grace_seconds: int = 30

    #: How often the scheduler runs.
    tick_seconds: float = 1.0

    #: How long /work holds a connection before answering 204.
    long_poll_hold_seconds: float = 30.0

    #: How long a long-poll loop sleeps between claim attempts.
    long_poll_retry_seconds: float = 1.0

    session_ttl_days: int = 30
    code_max_bytes: int = 256 * 1024
    password_min_length: int = 8

    #: Set by --secure-cookies in production. Off by default so local http
    #: development works; forgetting it in production sends the cookie in the
    #: clear, which docs/server-接口契约.md records as an accepted limitation.
    secure_cookies: bool = False
