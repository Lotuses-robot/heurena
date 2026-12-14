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

    #: How fast a model download is assumed to be, in bytes per second, when
    #: the dispatch's prefetch window is derived from the manifest's byte
    #: count (`docs/模型就绪预取.md`). Half the measured 10 KB/s link, so a
    #: window is generous rather than a guess that fails a slow evaluation.
    #:
    #: **The driver derives its own window from a faster rate**, which is what
    #: makes it give up and report first instead of being silently reclaimed
    #: here -- the same direction as "read timeout > server hold".
    prefetch_bytes_per_second: int = 5 * 1024

    #: Added to every prefetch window: TLS handshake, connection setup and the
    #: round trip of the ready call itself. Per dispatch rather than per model,
    #: because a dispatch fetches at most two models on one link.
    prefetch_margin_seconds: int = 120

    #: How often the scheduler runs.
    tick_seconds: float = 1.0

    #: How long /work holds a connection before answering 204.
    long_poll_hold_seconds: float = 30.0

    #: How long a long-poll loop sleeps between claim attempts.
    long_poll_retry_seconds: float = 1.0

    session_ttl_days: int = 30

    #: The most source one submission may carry, in UTF-8 bytes.
    #:
    #: **This is the line between "enough for an algorithm" and "not enough
    #: for a model", and that is deliberate.** 256 KiB holds roughly 100k
    #: float32 parameters once compressed, which is enough for a toy policy
    #: network and not enough to beat a search. Weights belong in `model.bin`
    #: (64 MiB per upload, 512 MiB per person per problem), not in the source.
    #:
    #: Raising it would also cost real memory on every dispatch: the code is
    #: read and inlined into the `/work` payload, and every submission row
    #: keeps its code forever. For scale, the reference player is 11.6 KiB and
    #: the packs' judges are 23 KiB -- real code sits 20x under the limit.
    #:
    #: **Known and accepted:** a player can hide ~190 KiB of data inside the
    #: source (base64), which does not count against the model quota. It is
    #: not worth blocking -- the payoff (190 KiB) against the quota (512 MiB)
    #: is negligible, and the source is public, so a hidden weight is not
    #: hidden.
    code_max_bytes: int = 256 * 1024

    #: The largest JSON body any endpoint will read, in bytes.
    #:
    #: **Every JSON route was reading `await request.body()` with no cap.** A
    #: single request with a two-gigabyte body would be read into memory before
    #: any code had a chance to look at it -- an unauthenticated way to run the
    #: server out of memory. The submission upload checks `Content-Length`
    #: first, but that was the only route that did.
    #:
    #: 1 MiB is far above anything the API accepts: the largest real payload is
    #: a submission, and that goes through multipart with its own limit, not
    #: through this one.
    json_max_bytes: int = 1024 * 1024

    #: Login attempts allowed per client IP inside `login_window_seconds`.
    #:
    #: **Counted per IP, not per username.** Locking a username lets anyone
    #: deny a specific person their account by failing on purpose; an IP is
    #: the thing an attacker actually has to change.
    #:
    #: 50 is deliberately loose. It stops a script trying a password list, and
    #: it does not notice a person mistyping their password a few times -- nor
    #: a shared campus or office address where several people are logging in.
    #: Tightening it trades those people's access for protection the hash cost
    #: (scrypt) already provides against slow brute force.
    login_attempts: int = 50

    #: The window those attempts are counted over, and how long a blocked IP
    #: stays blocked once it has used them up.
    login_window_seconds: int = 300
    login_block_seconds: int = 300

    #: Whether `X-Forwarded-For` may be believed.
    #:
    #: **Off means "use the socket address".** The header is set by the
    #: client as easily as by a proxy, so honouring it unconditionally lets
    #: anyone bypass a per-IP limit by inventing an address. Turn this on only
    #: when every request really does arrive through a reverse proxy you
    #: control -- the deployment here is Caddy on a public host forwarding to
    #: this machine, so the socket address is always the tunnel's.
    trust_forwarded_for: bool = False

    password_min_length: int = 8

    #: Where `model.bin` blobs live. The sandbox downloads them by hash; this
    #: path never leaves the server.
    #:
    #: **An absolute path on a native filesystem, not a 9p/CIFS mount.**
    #: Collection and the download endpoint read these files; on 9p they are
    #: slow. (The database has the same constraint, for the same class of
    #: reason -- see `CLAUDE.md`.) The path stays on this machine: the sandbox
    #: gets bytes over HTTP.
    models_dir: str = "/srv/heurena/models"
    #: Set by --secure-cookies in production. Off by default so local http
    #: development works; forgetting it in production sends the cookie in the
    #: clear, which docs/api.md records as an accepted limitation.
    secure_cookies: bool = False
