"""The two sandbox endpoints: /work and /result.

Both are thin. `/work` claims a record and assembles a pack from it; `/result`
asks `records.finish` whether the key is current, and only then hands the answer
to the problem type's handler -- in the same transaction, because a crash
between "marked finished" and "rating updated" cannot be repaired afterwards.

Neither knows what a versus game is. The handler comes from a registry that
`api/app.py` fills in.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass

from heurena_server.core import clock, packs
from heurena_server.core.errors import ApiError, UnusableOutcome
from heurena_server.dispatch import record as records

log = logging.getLogger(__name__)

#: Filled by api/app.py. kind -> callable(cur, record_id, outcome, now).
_handlers: dict[str, object] = {}

#: Also filled by api/app.py. kind -> callable(cur, record_id, now, gate).
#:
#: A second registry rather than one object with two methods, because the two
#: are called at different moments and may be absent independently: a problem
#: type could settle results without ever needing to advance anything (a
#: single-submission scoring type is exactly that). Keeping them separate
#: means "no advancer" is a normal state, not a broken handler.
_advancers: dict[str, object] = {}

#: Where the problem packs live on disk. `/work` re-reads a pack on every
#: dispatch, so a directory that disappeared after startup fails loudly rather
#: than shipping a pack with no judge.
_problems_dir = "/"


#: How many matches may run per problem. Opaque to dispatch -- it exists only
#: to be handed to an advancer, which is the only thing that understands it,
#: including whether it is per problem or global. A scalar rather than `cfg`
#: so dispatch does not start depending on the shape of the server's
#: configuration.
_gate = 1


def configure(*, handlers: dict, problems_dir: str,
              advancers: dict | None = None, gate: int = 1) -> None:
    global _handlers, _advancers, _problems_dir, _gate
    _handlers = dict(handlers)
    _advancers = dict(advancers or {})
    _problems_dir = problems_dir
    _gate = gate


def _authenticate(cur, token: str) -> str:
    """Check the token, returning its hash for the caller to reuse.

    The database stores SHA-256 of the token, so the lookup is by hash and the
    plaintext never has to exist anywhere in the server. Returning the digest
    saves the caller from hashing again when it needs to write to the same row.
    """
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    cur.execute("SELECT 1 FROM sandboxes WHERE token_hash=?", (digest,))
    if cur.fetchone() is None:
        raise ApiError(401, "unauthorized", "unknown sandbox token")
    return digest


#: How long after its last poll a sandbox still counts as connected.
#:
#: A sandbox holds each `/work` for up to 30 seconds, so a healthy one touches
#: its row at least once per hold. Thirty seconds of margin on top covers the
#: retry gap after a 204 and one missed round trip. Anything waiting longer
#: than this is not connected, whatever its process table says.
SANDBOX_ONLINE_WINDOW_SECONDS = 60


def sandbox_status(cur, *, now: str) -> list[dict]:
    """Every whitelisted sandbox and whether it has been seen recently.

    "Online" can only mean "polled recently": a sandbox reaches out to the
    server and nothing reaches back, so a silent row is the only signal there
    is. A process that is running but unable to reach the server -- wrong URL,
    network down, a rejected token -- looks exactly like one that is not
    running, which is the honest answer for an operator.

    The clock is passed in, not read here, so a test can place it anywhere.
    """
    cur.execute(
        "SELECT label, created_at, last_poll_at FROM sandboxes ORDER BY label"
    )
    status = []
    for label, created_at, last_poll_at in cur.fetchall():
        since = None
        if last_poll_at is not None:
            since = int(
                (clock.parse(now) - clock.parse(last_poll_at)).total_seconds()
            )
        status.append({
            "label": label,
            "createdAt": created_at,
            "lastPollAt": last_poll_at,
            "secondsSincePoll": since,
            "online": since is not None and since <= SANDBOX_ONLINE_WINDOW_SECONDS,
        })
    return status


@dataclass(frozen=True)
class Dispatch:
    """A claimed evaluation, ready to send.

    Two parts because they travel to different places: `payload` is the JSON
    body, `dispatched_at` becomes the Date header. Putting the timestamp inside
    the payload and popping it later would make a wire field look like a
    private channel.
    """

    payload: dict
    dispatched_at: str


def work(cur, *, token: str, now: str, grace_seconds: int,
         resolve_files=None) -> Dispatch | None:
    """Claim one evaluation for this sandbox, or None if there is nothing."""
    digest = _authenticate(cur, token)

    # Record the contact before anything else can fail. This is the only
    # evidence that a sandbox is alive -- it reaches out, nothing reaches back
    # -- so it must be written even when the claim finds nothing to hand out.
    cur.execute(
        "UPDATE sandboxes SET last_poll_at=? WHERE token_hash=?",
        (now, digest),
    )

    claimed = records.claim(
        cur, token=token, now=now, deadline=_deadline(now, 0, grace_seconds)
    )
    if claimed is None:
        return None

    cur.execute(
        "SELECT judge_path, estimated_duration_ms, total_memory_mb"
        " FROM problems WHERE id=?",
        (claimed.problem_id,),
    )
    judge_path, duration_ms, memory_mb = cur.fetchone()

    # The deadline depends on the problem, which is only known after the claim.
    # Setting it now is safe: the caller holds the transaction, so no other
    # request can observe the provisional value.
    deadline = _deadline(now, 2 * duration_ms // 1000, grace_seconds)
    cur.execute("UPDATE records SET deadline_at=? WHERE id=?", (deadline, claimed.id))

    try:
        pack_files = packs.load_pack(
            f"{_problems_dir}/{claimed.problem_id}"
        ).files()
    except packs.LoadError as exc:
        # The pack was loadable when the server started. Losing it now is a
        # deployment mistake; failing the dispatch is better than sending a
        # judge-less pack.
        raise ApiError(500, "internal_error", f"problem unreadable: {exc}") from exc

    # `claimed.files` may hold references rather than code (L63). The
    # resolver is injected by the composition point: dispatch must not import
    # `versus` (docs/server-模块划分.md §五), and a problem type that stores
    # literal files needs no resolver at all.
    player_files = (resolve_files(cur, claimed.files) if resolve_files
                    else claimed.files)
    files = {**pack_files, **player_files}
    files["heurena.json"] = json.dumps({"seed": claimed.seed})

    return Dispatch(
        payload={
            "evaluationId": str(claimed.id),
            "key": claimed.key,
            "files": files,
            "entry": judge_path,
            "killLimits": {"wallMs": 2 * duration_ms, "memMb": memory_mb},
            "maxPlayers": claimed.players,
        },
        dispatched_at=claimed.dispatched_at,
    )


def result(cur, *, token: str, body: dict, now: str) -> str:
    """Settle a sandbox's answer. Returns the outcome for the http layer.

    The three return values map to the protocol's three answers:

        "ok"        -> 200, the result was accepted
        "duplicate" -> 200, already accepted; say so rather than 409, which
                       would make the sandbox log a rejection for something
                       that succeeded
        "expired"   -> 409, this dispatch no longer exists
    """
    _authenticate(cur, token)

    if not isinstance(body, dict):
        raise ApiError(400, "bad_request", "body must be a JSON object")

    key = body.get("key")
    if not isinstance(key, str):
        raise ApiError(400, "bad_request", "missing key")

    # Two very different things arrive as ok:false and they must not be
    # conflated:
    #
    #   insufficient_memory  the sandbox declined to start the task. Nothing
    #                        ran, so the record goes back to the pool and this
    #                        machine is cooled down (§3.4 / §4.7).
    #
    #   anything else        the task ran and failed -- a wall kill, a crashed
    #                        judge, a memory kill. That is a real result: the
    #                        record settles as a failure and the scheduler
    #                        decides whether to try again. Treating it as a
    #                        refusal would re-dispatch it every cooldown
    #                        forever, which is exactly what happened.
    if body.get("ok") is False:
        kind = (body.get("error") or {}).get("kind", "")
        if kind == "insufficient_memory":
            return _refused(cur, token=token, key=key, body=body, now=now)
        return _failed(cur, key=key, body=body, now=now)

    finished = records.finish(cur, key=key, now=now)
    if finished.status != "ok":
        return finished.status

    record = finished.record
    cur.execute("SELECT kind FROM problems WHERE id=?", (record.problem_id,))
    kind = cur.fetchone()[0]

    handler = _handlers.get(kind)
    if handler is None:
        raise ApiError(500, "internal_error", f"no handler for kind {kind!r}")

    try:
        handler(cur, record_id=record.id, outcome=body.get("outcome"), now=now)
    except UnusableOutcome as exc:
        # The judge ran and said something this platform cannot settle.
        #
        # **Do not raise.** `records.finish` already flipped the record to
        # 'finished' inside this transaction; raising would roll that back and
        # leave the record 'dispatched' with a live key. The sandbox retries
        # the same bad payload five times, gives up, and the reclaim timer
        # hands the *same judge* the *same record* again -- forever. Measured
        # 2026-11-25: a judge whose outcome lacked `reason` wedged its match
        # permanently, and `_failure_streak` could not help because it counts
        # finished records with no verdict, which this one never became.
        #
        # Settling it as a failed evaluation is the truth: the evaluation ran
        # and produced nothing usable. It is also the shape the match logic
        # already understands -- no verdict, so the game does not count, and
        # three in a row abort the match with a reason an operator can read.
        #
        # Nothing the handler wrote is rolled back here, because a handler
        # that raises this has not written anything: every problem type parses
        # the outcome before its first write (versus/settle.py:62).
        log.warning(
            "evaluation %s produced an unusable outcome: %s", record.id, exc)
        outcome_error = exc
    else:
        outcome_error = None

    # The type's own work is done; now let it act on what the result makes
    # possible -- the next game, a finished match. Same transaction, so a
    # crash cannot leave a settled result with no successor.
    #
    # Separate from the handler rather than part of it: "what this result
    # means" and "what this match does next" are two jobs, and a type may need
    # only the first. A missing advancer is therefore normal, not an error.
    #
    # **Runs on the unusable-outcome path too**, and that is what makes the
    # failure recoverable: the advancer sees a finished game with no verdict,
    # starts a replacement, and aborts the match once the streak is long
    # enough, instead of the record sitting there waiting for nobody.
    advancer = _advancers.get(kind)
    if advancer is not None:
        advancer(cur, record_id=record.id, now=now, gate=_gate)
    if outcome_error is not None:
        return "unusable"
    return "ok"


def _refused(cur, *, token: str, key: str, body: dict, now: str) -> str:
    """Put a refusal back into the pool and cool this machine down.

    Returns "expired" if the key is not current -- the record was reclaimed or
    already settled, so there is nothing to undo.
    """
    cur.execute(
        "SELECT id FROM records WHERE key=? AND state='dispatched'", (key,)
    )
    row = cur.fetchone()
    if row is None:
        return "expired"
    record_id = row[0]

    kind = (body.get("error") or {}).get("kind", "")
    detail = (body.get("error") or {}).get("detail", "")[:500]
    cur.execute(
        "INSERT INTO refusals (sandbox_token, record_id, refused_at, detail)"
        " VALUES (?,?,?,?)",
        (token, record_id, now, f"{kind}: {detail}" if kind else detail),
    )
    cur.execute(
        "UPDATE records SET state='created', key=NULL"
        " WHERE id=? AND key=? AND state='dispatched'",
        (record_id, key),
    )
    # `dispatches` is left alone: the evaluation was never run, so no attempt
    # against the wall clock happened. `claim` incremented it optimistically.
    cur.execute("UPDATE records SET dispatches=dispatches-1 WHERE id=?", (record_id,))

    log.warning(
        "evaluation %s refused by %s: %s", record_id, token[:8], kind or "no kind"
    )
    return "ok"


def _failed(cur, *, key: str, body: dict, now: str) -> str:
    """A task that ran and failed. Settle it; do not put it back in the pool.

    The evaluation consumed machine time, so `dispatches` stays as claimed. The
    record ends with no outcome, which is the truth: there is no verdict to
    store. The scheduler sees a finished game with no verdict and starts a
    replacement for the match.
    """
    finished = records.finish(cur, key=key, now=now)
    if finished.status != "ok":
        return finished.status
    error = body.get("error") or {}
    log.warning(
        "evaluation %s failed: %s %s",
        finished.record.id,
        error.get("kind", "unknown"),
        str(error.get("detail", ""))[:200],
    )
    return "ok"


def _deadline(now: str, wall_seconds: int, grace_seconds: int) -> str:
    """`now` + the evaluation's wall clock + the grace for the return trip (S55)."""
    return clock.plus(now, seconds=wall_seconds + grace_seconds)