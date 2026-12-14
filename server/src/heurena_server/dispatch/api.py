"""The three sandbox endpoints: /work, /ready and /result.

All are thin. `/work` claims a record and assembles a pack from it; `/ready`
re-anchors that record's dispatch moment once the driver has the models;
`/result` asks `records.finish` whether the key is current, and only then hands
the answer to the problem type's handler -- in the same transaction, because a
crash between "marked finished" and "rating updated" cannot be repaired
afterwards.

Neither knows what a versus game is. The handler comes from a registry that
`api/app.py` fills in.

**The `/work` body is the sandbox's protocol document**, and the shape
is load-bearing:

    judge.entry + judge.files   the pack's own files, and only those
    players.<side>.source       a player's code, inline, and the only way in
    players.<side>.modelRef     the model's sha256, or null
    models                      those models' hashes and byte counts
    limits / judgeMemMb / evaluationWallMs / maxPlayers

It replaced a single flat `files` map that merged the pack and the players
together. That merge was the whole of Z1: a player could submit a file named
`judge.py`, win the merge, and have it run as the judge -- as root, outside the
sandbox, holding the RPC socket. There is no merge any more, so there is
nothing to win.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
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

#: Where this process writes model blobs. The default is the deployment's; a
#: test passes a temp dir. The sandbox no longer reads this path: it fetches
#: bytes from the download endpoint (contract §1.3 ①).
_models_dir = "/srv/heurena/models"

#: How many matches may run per problem. Opaque to dispatch -- it exists only
#: to be handed to an advancer, which is the only thing that understands it,
#: including whether it is per problem or global. A scalar rather than `cfg`
#: so dispatch does not start depending on the shape of the server's
#: configuration.
_gate = 1


#: The prefetch window's two inputs (`docs/模型就绪预取.md`). Defaults match
#: `config.Config`; the composition point passes the configured values.
_prefetch_bytes_per_second = 5 * 1024
_prefetch_margin_seconds = 120


def configure(*, handlers: dict, problems_dir: str,
              advancers: dict | None = None, gate: int = 1,
              models_dir: str | None = None,
              prefetch_bytes_per_second: int | None = None,
              prefetch_margin_seconds: int | None = None) -> None:
    global _handlers, _advancers, _problems_dir, _gate, _models_dir
    global _prefetch_bytes_per_second, _prefetch_margin_seconds
    _handlers = dict(handlers)
    _advancers = dict(advancers or {})
    _problems_dir = problems_dir
    _gate = gate
    if models_dir is not None:
        _models_dir = models_dir
    if prefetch_bytes_per_second is not None:
        _prefetch_bytes_per_second = prefetch_bytes_per_second
    if prefetch_margin_seconds is not None:
        _prefetch_margin_seconds = prefetch_margin_seconds


def configure_models_dir(path: str) -> None:
    """Point the blob directory at a different one. For tests and deployments.

    Separate from `configure` because most call sites (every dispatch test)
    never touch a model and should not have to know the directory exists.
    """
    global _models_dir
    _models_dir = path


def models_dir() -> str:
    """The directory model blobs are written to, and read from first.

    `versus.api.put_submission` writes the file and the download endpoint
    reads it, so they share one value.
    """
    return _models_dir


#: `modelRef` and the download endpoint's path component. Exactly what
#: `models.hash` holds: lowercase sha256 hex.
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")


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

    try:
        pack = packs.load_pack(f"{_problems_dir}/{claimed.problem_id}")
    except packs.LoadError as exc:
        # The pack was loadable when the server started. Losing it now is a
        # deployment mistake; failing the dispatch is better than sending a
        # judge-less pack.
        raise ApiError(500, "internal_error", f"problem unreadable: {exc}") from exc

    # The whole evaluation's wall clock. One definition (`packs`), checked by
    # `checkpack`, sent here -- `evaluationWallMs` and the record's deadline
    # are the same number, and the contract says it must be greater than twice
    # one player's clock so a hung player is caught before the outer clock
    # fires. `estimatedDurationMs` is no longer part of this arithmetic: it
    # was a third clock nobody compared.
    evaluation_wall_ms = packs.evaluation_wall_ms(pack.limits)

    # `claimed.files` may hold references rather than code (L63). The
    # resolver is injected by the composition point: dispatch must not import
    # `versus` (docs/server-模块划分.md §五), and a problem type that stores
    # literal files needs no resolver at all.
    #
    # Its **new** job is the whole `players` block: from the record's files it
    # returns `{side: {"source", "language", "modelRef"}}`. That is the only
    # channel by which a player's code reaches the driver, and it is a
    # different channel from `judge.files` -- which is Z1's fix, not a
    # tidy-up.
    players = (resolve_files(cur, claimed.files) if resolve_files
               else _literal_players(claimed.files))
    model_bytes: dict[str, int] = {}
    for side, player in players.items():
        # Contract §1.3 ③ / §1.2: the pack's `resources` reach **both** the
        # judge's directory and every player's sandbox directory. The server
        # names them here; the driver copies them into each player's directory
        # (a player's source is inline, but a resource like `renju.py` is a
        # file it may `import`). Named on each side rather than once at the top
        # level so the driver has no cross-references to resolve.
        #
        # **A resolver may add its own names**, and engineering does: a player
        # there reads `heurena.json` itself, and the driver only copies a
        # `judge.files` entry into a player's directory when that player names
        # it. The resolver is the only side that knows a type's players read
        # the seed, so this is where the addition belongs. Merged rather than
        # overwritten, and the type's names come last so a pack cannot hide
        # one behind its own `resources` list.
        extra = player.pop("resources", None) or []
        player["resources"] = list(pack.resources) + [
            name for name in extra if name not in pack.resources]
        # `modelId` -> the contract's `modelRef`, the model's sha256. The bytes
        # never travel in JSON: a model is up to 64 MiB and contract §1.3 ①
        # says the driver downloads them. `None` when the player has no model.
        ref, size = _model_ref(cur, player.pop("modelId", None))
        player["modelRef"] = ref
        if ref is not None:
            model_bytes[ref] = size

    models = [{"hash": digest, "bytes": size}
              for digest, size in sorted(model_bytes.items())]

    # The deadline depends on the problem, which is only known after the claim.
    # Setting it now is safe: the caller holds the transaction, so no other
    # request can observe the provisional value. Rounded up: `clock` has
    # second resolution, and rounding down would make the record expire before
    # the evaluation the driver was told to run.
    #
    # **One window, and the manifest decides which one.** With models the
    # driver fetches bytes before it starts the evaluation, so the window
    # covers the fetch; `ready` replaces it wholesale with the evaluation's own
    # (`docs/模型就绪预取.md`). Without models it is the evaluation's window,
    # unchanged.
    window_seconds = (
        _prefetch_seconds(sum(model_bytes.values())) if models
        else _ceil_seconds(evaluation_wall_ms))
    deadline = _deadline(now, window_seconds, grace_seconds)
    cur.execute("UPDATE records SET deadline_at=? WHERE id=?", (deadline, claimed.id))

    judge_files = pack.judge_files()
    # The seed: the judge reads `heurena.json` from its working directory to
    # decide who plays black, so the server writes it beside the judge's own
    # files. **Through `judge.files`, not a top-level field** -- the contract's
    # shape (§1.1) has nowhere else to put it, and the driver already writes
    # every `judge.files` entry into the judge's directory. A pack file may not
    # be named `heurena.json` (`packs.RESERVED_NAMES`), so nothing can shadow
    # it.
    judge_files["heurena.json"] = json.dumps({"seed": claimed.seed})

    return Dispatch(
        payload={
            "evaluationId": str(claimed.id),
            "key": claimed.key,
            "judge": {
                # The pack's entry file. `judge_files` holds the entry and the
                # declared resources and nothing else -- never a player's code.
                "entry": pack.judge_path,
                "files": judge_files,
            },
            "players": players,
            "models": models,
            "limits": dict(pack.limits),
            "judgeMemMb": pack.judge_mem_mb,
            "evaluationWallMs": evaluation_wall_ms,
            "maxPlayers": claimed.players,
        },
        dispatched_at=claimed.dispatched_at,
    )


def _literal_players(files: dict) -> dict:
    """The `players` block for a record that stores literal files.

    Two shapes reach here: a versus record (always a resolver, in production)
    and a test or a future problem type that stores code directly. The second
    has no language and no submission, so the file's own name is the only thing
    that can say what it is -- `player_a.py` -> side `a`, language `python`.

    A file that is not `player_<side>.<suffix>` is **ignored**: the contract
    says a player's code has exactly one entry point, and inventing one for an
    unrecognised name would reopen the door Z1 closed.
    """
    players = {}
    for name, value in files.items():
        stem, _dot, suffix = name.partition(".")
        if not stem.startswith("player_") or stem[7:] not in ("a", "b"):
            continue
        language = _LANGUAGE_BY_SUFFIX.get(suffix)
        if language is None:
            continue
        players[stem[7:]] = {
            "source": value,
            "language": language,
            # A literal record has no submission and therefore no model. The
            # key is present so both producers (`resolve_files` and this one)
            # hand `work()` the same shape; it is popped and replaced with
            # `modelRef` there.
            "modelId": None,
        }
    return players


#: The reverse of `versus.advance.SUFFIX`. Kept local: dispatch must not import
#: versus, and the mapping is only used by `_literal_players`, which exists for
#: records written outside the versus path.
_LANGUAGE_BY_SUFFIX = {"py": "python", "cpp": "cpp", "c": "c"}


def _model_ref(cur, model_id: int | None) -> tuple[str | None, int]:
    """The sha256 of a model blob and its size, or (None, 0).

    **An identifier, not the bytes and not a path** (contract §1.3 ①): a model
    is up to 64 MiB, and a path would belong to one machine while the payload
    crosses between two. The driver downloads by this hash and checks that the
    bytes hash to it.

    The hash is also what names the file on disk and keys the driver's cache,
    so two submissions of the same bytes share one download.

    The size is what the prefetch window is derived from, and only this side
    knows it -- `models.size_bytes` (`docs/模型就绪预取.md`).

    `None` for a model that has been garbage-collected (`content IS NULL`): the
    row and hash survive, but the bytes are gone. Contract §1.2 allows a null
    `modelRef`; a hash the endpoint answers 404 for would fail the player's
    spawn, and a collected model is not the player's fault.
    """
    if model_id is None:
        return None, 0
    cur.execute("SELECT hash, size_bytes, content IS NOT NULL FROM models"
                " WHERE id=?", (model_id,))
    row = cur.fetchone()
    if row is None:
        # Cannot happen through the write path: `submissions.model_id`
        # references `models(id)` and rows are never deleted (only their
        # `content` is cleared). A dangling id means a hand-edited database,
        # and failing the dispatch is better than a judge reading a
        # non-existent file mid-game.
        raise ApiError(
            500, "internal_error",
            f"submission refers to model {model_id}, which does not exist")
    digest, size, present = row
    if not present:
        return None, 0
    return digest, size


def model_access(cur, *, token: str, digest: str) -> dict:
    """Where the bytes for `digest` are: a disk path, or the database.

    The disk file is the normal case -- every upload writes one. A migrated
    database has only `content`, so the endpoint falls back to the BLOB; both
    absent means collected, and that is the `modelRef: null` case seen from
    the other side.

    Returns `{"size", "path"}`. `path` is None when the bytes are only in the
    database, and the caller streams `model_chunk` reads in that case.
    """
    _authenticate(cur, token)
    if not _DIGEST_RE.fullmatch(digest):
        raise ApiError(404, "model_not_found", "no such model")
    cur.execute(
        "SELECT id, size_bytes, content IS NOT NULL, length(content)"
        " FROM models WHERE hash=?", (digest,))
    row = cur.fetchone()
    if row is None or not row[2]:
        raise ApiError(404, "model_not_found", "no such model")
    model_id, size, _, in_db = row
    path = os.path.join(_models_dir, f"{digest}.bin")
    return {
        "id": model_id,
        "size": in_db if in_db is not None else size,
        "path": path if os.path.isfile(path) else None,
    }


def model_chunk(cur, *, model_id: int, offset: int, length: int) -> bytes:
    """`length` bytes of `models.content` starting at `offset`, for streaming.

    One slice per call keeps the download out of a single allocation: the
    endpoint pulls them one at a time and writes each as it arrives, so a
    64 MiB model costs one slice of memory rather than its whole size. SQLite
    reads only the pages the slice touches.
    """
    cur.execute("SELECT substr(content, ?, ?) FROM models WHERE id=?",
                (offset + 1, length, model_id))
    row = cur.fetchone()
    return (row[0] if row and row[0] is not None else b"")


def ready(cur, *, token: str, body: dict, now: str, grace_seconds: int) -> str:
    """Re-anchor a dispatch at the moment its models are in place.

    Returns the new dispatch moment, or "expired" when the key is no longer
    this record's current dispatch -- reclaimed, settled, or never known.

    **Every arrival re-anchors.** There is no "already ready" state: the
    driver sends one ready per dispatch and its retries are the same beat, so
    the only rule needed is that the key must still be current. A late ready
    for a reclaimed dispatch therefore cannot resurrect it (`模型就绪预取.md`).

    The evaluation's wall clock comes from the pack, re-read here for the same
    reason `/work` re-reads it: a pack that changed on disk fails loudly rather
    than anchoring a window nobody can reproduce.
    """
    _authenticate(cur, token)

    if not isinstance(body, dict):
        raise ApiError(400, "bad_request", "body must be a JSON object")
    key = body.get("key")
    if not isinstance(key, str):
        raise ApiError(400, "bad_request", "missing key")

    cur.execute("SELECT problem_id FROM records WHERE key=? AND state='dispatched'",
                (key,))
    row = cur.fetchone()
    if row is None:
        return "expired"

    try:
        pack = packs.load_pack(f"{_problems_dir}/{row[0]}")
    except packs.LoadError as exc:
        raise ApiError(500, "internal_error", f"problem unreadable: {exc}") from exc

    deadline = _deadline(now, _ceil_seconds(packs.evaluation_wall_ms(pack.limits)),
                         grace_seconds)
    records.reanchor(cur, key=key, now=now, deadline=deadline)
    return now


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
    store.

    **The advancer runs here too**, exactly as on the `ok:true` path. A
    finished game with no verdict is still a game the match has to account
    for: it needs a replacement, and three in a row must abort the match. Left
    to the scheduler's one-second sweep, that was true only while the sweep
    existed -- and a judge that crashes on every game would have stranded its
    match the moment the sweep went away.

    No try/except around the advancer, because the `ok:true` branch has none
    either: an exception rolling this transaction back is the behaviour both
    paths share, and `records.finish` is idempotent when the sandbox retries.
    """
    finished = records.finish(cur, key=key, now=now)
    if finished.status != "ok":
        return finished.status

    record = finished.record
    error = body.get("error") or {}
    log.warning(
        "evaluation %s failed: %s %s",
        record.id,
        error.get("kind", "unknown"),
        str(error.get("detail", ""))[:200],
    )

    # Same lookup and same "absent is normal" rule as the `ok:true` path: the
    # kind registry, not the versus table, decides whether anything can be
    # advanced -- and a problem type with no advancer is a valid type.
    cur.execute("SELECT kind FROM problems WHERE id=?", (record.problem_id,))
    kind = cur.fetchone()[0]
    advancer = _advancers.get(kind)
    if advancer is not None:
        advancer(cur, record_id=record.id, now=now, gate=_gate)
    return "ok"


def _prefetch_seconds(total_bytes: int) -> int:
    """How long fetching `total_bytes` may take, from the manifest's sizes.

    Derived rather than fixed: models span 65 KB to 64 MiB, and one generous
    constant would make a small model's failure take an hour to surface while
    possibly being too short for a large one (`模型就绪预取.md`).

    Rounded up, and at least one second, so a manifest of tiny models still
    gets a window that contains its own round trips.
    """
    return max(1, -(-total_bytes // _prefetch_bytes_per_second)
               + _prefetch_margin_seconds)


def _deadline(now: str, wall_seconds: int, grace_seconds: int) -> str:
    """`now` + the evaluation's wall clock + the grace for the return trip (S55)."""
    return clock.plus(now, seconds=wall_seconds + grace_seconds)


def _ceil_seconds(milliseconds: int) -> int:
    """Milliseconds rounded **up** to whole seconds.

    `clock` stores second resolution, so a deadline has to pick one. Rounding
    down would hand the record a deadline earlier than the evaluation the
    driver was told to run -- a late but correct answer would be reclaimed
    mid-flight and re-dispatched.
    """
    return -(-milliseconds // 1000)