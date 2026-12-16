"""records: the evaluation primitive.

Six operations, all taking a cursor. The caller owns the transaction; nothing
here commits. That is deliberate -- `finish` must run in the same transaction as
whatever the problem type does with the answer, or a crash between them leaves
an evaluation marked finished with no rating update.

Nothing in this module interprets `files`, `players` or `seed`. They are the
problem type's data, stored at create time and handed back by `get`/`claim`.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from heurena_server.core import clock
from typing import Literal

#: 对接报告 §2.6. After refusing an evaluation, a sandbox is not offered it
#: again for this long. Sandbox cannot tell "this task" from "another task its
#: size", so the cooldown has to be enforced here.
REFUSAL_COOLDOWN_SECONDS = 5


@dataclass(frozen=True)
class Record:
    """A row of `records`, with `files` already decoded."""

    id: int
    problem_id: str
    seed: str
    files: dict[str, str]
    players: int
    state: str
    key: str | None
    sandbox_token_hash: str | None
    dispatched_at: str | None
    deadline_at: str | None
    dispatches: int
    created_at: str
    finished_at: str | None


FinishStatus = Literal["ok", "duplicate", "expired"]


@dataclass(frozen=True)
class FinishResult:
    status: FinishStatus
    record: Record | None


_COLUMNS = (
    "id, problem_id, seed, files, players, state, key, sandbox_token_hash, "
    "dispatched_at, deadline_at, dispatches, created_at, finished_at"
)


def _row(row: tuple) -> Record:
    return Record(
        id=row[0],
        problem_id=row[1],
        seed=row[2],
        files=json.loads(row[3]),
        players=row[4],
        state=row[5],
        key=row[6],
        sandbox_token_hash=row[7],
        dispatched_at=row[8],
        deadline_at=row[9],
        dispatches=row[10],
        created_at=row[11],
        finished_at=row[12],
    )


def create(
    cur,
    *,
    problem_id: str,
    seed: str,
    files: dict[str, str],
    players: int,
    now: str,
) -> int:
    """Insert a record in state 'created'. Returns its id.

    `files` and `players` are the problem type's decision and are stored as
    given; this module never looks inside them.
    """
    cur.execute(
        "INSERT INTO records (problem_id, seed, files, players, state, created_at)"
        " VALUES (?,?,?,?, 'created', ?)",
        (problem_id, seed, json.dumps(files, ensure_ascii=False), players, now),
    )
    return cur.lastrowid


def get(cur, record_id: int) -> Record:
    cur.execute(f"SELECT {_COLUMNS} FROM records WHERE id=?", (record_id,))
    row = cur.fetchone()
    if row is None:
        raise KeyError(f"no record {record_id}")
    return _row(row)


def token_hash(token: str) -> str:
    """What goes in `records.sandbox_token_hash` and `refusals.sandbox_token_hash`."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def claim(cur, *, token: str, now: str, deadline: str) -> Record | None:
    """Hand the oldest dispatchable record to `token`, or None.

    One statement does the choosing and the taking, so two sandboxes asking at
    the same moment cannot both get the same record.

    A record this sandbox refused within GRACE_SECONDS is skipped -- Sandbox
    cannot tell "this task" from "another task its size", so the cooldown has
    to be enforced here.
    """
    key = secrets.token_urlsafe(16)
    digest = token_hash(token)
    cur.execute(
        """
        UPDATE records
           SET state         = 'dispatched',
               key           = ?,
               sandbox_token_hash = ?,
               dispatched_at = ?,
               deadline_at   = ?,
               dispatches    = dispatches + 1
         WHERE id = (
           SELECT r.id FROM records r
            WHERE r.state = 'created'
              AND NOT EXISTS (
                SELECT 1 FROM refusals f
                 WHERE f.record_id = r.id
                   AND f.sandbox_token_hash = ?
                   AND f.refused_at > ?)
            ORDER BY r.created_at, r.id
            LIMIT 1)
        RETURNING id
        """,
        (key, digest, now, deadline, digest, _cooldown_start(now)),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return get(cur, row[0])


def finish(cur, *, key: str, now: str) -> FinishResult:
    """Settle which of three things this key arrival is.

    * `ok`        -- this is the current dispatch; the record is now finished
    * `duplicate` -- already finished with this key; the caller should answer
                     200 and do nothing
    * `expired`   -- the key is unknown, or belongs to a dispatch that was
                     reclaimed; the caller should answer 409

    The judge's answer is not stored here -- that belongs to the problem type,
    which writes it in its own table inside the same transaction.
    """
    cur.execute(
        "UPDATE records SET state='finished', finished_at=?"
        " WHERE key=? AND state='dispatched'",
        (now, key),
    )
    if cur.rowcount == 1:
        cur.execute(f"SELECT {_COLUMNS} FROM records WHERE key=?", (key,))
        return FinishResult("ok", _row(cur.fetchone()))

    cur.execute("SELECT state FROM records WHERE key=?", (key,))
    row = cur.fetchone()
    if row is not None and row[0] == "finished":
        return FinishResult("duplicate", None)
    return FinishResult("expired", None)


def reanchor(cur, *, key: str, now: str, deadline: str) -> None:
    """Move a live dispatch's start and expiry to `now` and `deadline`.

    Called when the driver reports its models are in place: the evaluation's
    wall clock starts there, not at the claim, so the record has to say so too
    (`docs/模型就绪预取.md`). One window replaces the other -- the prefetch
    allowance is not carried into the evaluation.

    **Only the current dispatch.** `state='dispatched'` and the key together
    are what make a late arrival for a reclaimed or settled record a no-op;
    the caller checks the same predicate before it computes anything.

    The state stays `dispatched`, so the reclaim scan, the matchmaking gate and
    the model-collection guards keep reading one pair of states.
    """
    cur.execute(
        "UPDATE records SET dispatched_at=?, deadline_at=?"
        " WHERE key=? AND state='dispatched'",
        (now, deadline, key),
    )


def reclaim_expired(cur, *, now: str) -> int:
    """Return overdue dispatches to the pool. Returns how many.

    The key is cleared, so a late answer from the old dispatch no longer
    matches. `dispatches` keeps counting: the attempt did happen.
    """
    cur.execute(
        "UPDATE records SET state='created', key=NULL"
        " WHERE state='dispatched' AND deadline_at < ?",
        (now,),
    )
    return cur.rowcount


def invalidate_all_on_restart(cur) -> int:
    """Return every in-flight dispatch to the pool. Called once at startup.

    After a restart the server does not know which evaluations are still
    running. Leaving them dispatched would let an old result settle normally
    while the scheduler re-runs the same game, and the two could disagree about
    which code was tested. Invalidating the keys makes every stale answer
    409, and the re-dispatch starts clean.
    """
    cur.execute("UPDATE records SET state='created', key=NULL WHERE state='dispatched'")
    return cur.rowcount


def _cooldown_start(now: str) -> str:
    """`now` minus the refusal cooldown, in the same ISO-8601 format."""
    return clock.plus(now, seconds=-REFUSAL_COOLDOWN_SECONDS)