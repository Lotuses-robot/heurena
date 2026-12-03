"""Versus as a problem type: the two things core asks, and the end-time event.

`core/events.py` declares the seam: core knows *when*, a type knows *what*.
This module is versus's answer to that question. It is deliberately separate
from `versus/api.py`, which is the user-facing HTTP surface -- time callbacks
are not user-facing anything, and `api.py`'s contract is that every function
there is thin and reads a session. Neither holds for a freeze.

**Versus keeps no state table**, unlike engineering. "This track has ended" is
already true whenever `rating_snapshots` has a row for it: the snapshot *is*
the end, taken once at `ends_at`. Deriving the phase from it is not the old
bug -- the old bug was deriving *when to trigger* from it as well, which made
the scheduler retry a zero-row freeze forever. Here the trigger is an event
that is dropped after it fires, and the derivation only answers a query.

The zero-row hole therefore stays: a track where everybody was frozen at the
end time (L46) writes no snapshot, so it reads `ongoing` for ever. That is
accepted (L46) and unchanged by this refactor. Engineering does not have it
because it stores its own phase.
"""

from __future__ import annotations

from heurena_server.core import events
from heurena_server.versus import advance

#: What this type answers to in `problems.kind` and in the registries.
KIND = "versus"


def on_load(cur, *, pack, now: str) -> None:
    """Register the freeze for this problem's end time.

    One event per problem, keyed to `pack.ends_at`. The callback is the same
    for every problem -- it takes the id from the event, not from a closure --
    so a re-load cannot accumulate slightly different copies of it.
    """
    events.at(when=pack.ends_at, problem_id=pack.id, callback=on_end)


def on_end(cur, *, problem_id: str, now: str) -> bool:
    """Freeze this problem's ladders. One shot: always done afterwards.

    Idempotent through the snapshot check inside `_freeze_ended_tracks`, which
    is what makes a crash between two tracks safe: the next tick re-runs and
    skips the track that already has a snapshot.

    Returns `True` unconditionally. There is nothing to poll -- a freeze is a
    single INSERT ... SELECT and it has either happened or not.
    """
    advance.freeze_problem(cur, problem_id=problem_id, now=now)
    return True


def track_phases(cur, *, problem_id: str, now: str) -> dict[str, str]:
    """Per track: `ended` when its snapshot exists, else `ongoing`.

    `upcoming` never appears here -- core answers that before the start time
    and never calls a type for it. The signature allows it only because the
    protocol is shared with engineering, which also never returns it.
    """
    cur.execute("SELECT tracks FROM problems WHERE id=?", (problem_id,))
    row = cur.fetchone()
    if row is None:
        return {}
    return {
        track: ("ended" if _has_snapshot(cur, problem_id, track) else "ongoing")
        for track in _track_ids(row[0])
    }


def _has_snapshot(cur, problem_id: str, track: str) -> bool:
    """Whether this track's ladder has been frozen.

    Public within the type rather than through `store`, because the question
    is a phase question and phases belong to the type object, not the data
    layer (the design review's B1: `store.ladder` used to ask this itself and
    has no business knowing what "ended" means).
    """
    cur.execute(
        "SELECT 1 FROM rating_snapshots WHERE problem_id=? AND track=? LIMIT 1",
        (problem_id, track),
    )
    return cur.fetchone() is not None


def _track_ids(tracks_json: str) -> list[str]:
    """The declared track ids, tolerating a hand-edited row (L31)."""
    import json

    from heurena_server.versus.api import DEFAULT_TRACK

    try:
        value = json.loads(tracks_json)
        ids = [item["id"] for item in value
               if isinstance(item, dict) and isinstance(item.get("id"), str)]
        if ids:
            return ids
    except (TypeError, ValueError, KeyError):
        pass
    return [DEFAULT_TRACK["id"]]
