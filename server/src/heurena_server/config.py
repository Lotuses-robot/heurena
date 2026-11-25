"""Every tunable, in one place.

Nothing here is a magic number scattered through the code. Where a value came
from a decision, the ledger reference is beside it.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    #: How many matches may be running **per problem per track**, at once.
    #:
    #: Per (problem, track), not global: two matches on the same track would
    #: both settle ratings against a snapshot taken before either result
    #: landed, so a player's score would move by an amount neither Elo
    #: calculation accounted for. Different problems and different tracks
    #: share no pool and no rating, so they run in parallel -- one slot each by
    #: default. With two tracks on one problem, up to two matches run at once
    #: (L48).
    #:
    #: Raising this above 1 reintroduces the same problem within one track.
    #: The machinery supports it; the decision does not.
    max_running_per_problem: int = 1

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

    #: Where `model.bin` blobs live, and the root `modelRef` is built from.
    #:
    #: **An absolute path on a native filesystem, not `/mnt`.** The driver
    #: reads these files during an evaluation and the whole point of the path
    #: contract is that same-machine reads are cheap; on 9p they are not, and
    #: the repository itself lives on `/mnt/d` (`CLAUDE.md`'s deployment note
    #: already says SQLite cannot live there for the same class of reason).
    models_dir: str = "/srv/heurena/models"

    #: Set by --secure-cookies in production. Off by default so local http
    #: development works; forgetting it in production sends the cookie in the
    #: clear, which docs/server-接口契约.md records as an accepted limitation.
    secure_cookies: bool = False
