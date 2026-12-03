"""Time events: the clock, and the only thing core knows about problem types.

**The shape of the seam.** `core` knows two things about a problem: when it
starts, and when it ends. Both are columns on `problems`. What *happens* at
that moment -- freezing a ladder, starting a system test, publishing a final
board -- is the problem type's business, and core must not learn it.

So a type registers a callback against a moment, and core calls it when the
clock gets there. Nothing else crosses.

    versus      registers ends_at -> freeze the ladder       (one shot)
    engineering registers ends_at -> run the system test     (polls until done)

**A callback may say "not finished, ask again".** It returns `True` when the
work is done and the event should be dropped, `False` when it wants another
tick. Versus freezes synchronously and answers `True` the first time.
Engineering's system test runs for hours, so it answers `False` until the
results are in. Without the return value, a long-running event would have to
be re-registered from inside its own callback, which is a scheduler in a
scheduler.

**Events are registered at load time and live in memory.** `load_all` calls
each type's `on_load`, which calls `at()`. A restart rebuilds the registry
because `load_all` always runs again, in the same transaction as the rest of
startup. A problem added to the directory without a restart is not picked up
-- that was already true of the loader, and is not something this module
changes.

**A failing event must not take the others with it.** Every event runs in its
own transaction, driven by `scheduler`. If engineering's system test raises,
versus's freeze still commits and the next tick still runs. The alternative --
one transaction for the whole batch -- is the failure mode `scheduler.py`'s
module docstring was written to prevent: one component's bug rolling back
another component's recovery, every second, forever.

**Ordering is `(when, seq)`, never the callback.** Two events for the same
problem at the same moment is a normal thing to want (freeze the ladder *and*
publish the final board at `ends_at`), and sorting tuples that contain a
function raises `TypeError` in Python 3. `seq` is the registration counter, so
ties break in the order the type registered them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Protocol

log = logging.getLogger(__name__)

#: The words a type may use to describe a track. Core does not interpret any
#: of them; it validates the vocabulary so a typo in a problem type surfaces
#: in the log instead of rendering as a blank phase in the client.
PHASES = frozenset({"upcoming", "ongoing", "ending", "ended"})


class TypeUnavailable(LookupError):
    """No problem type is registered for this kind.

    Ordinary when a pack exists on disk whose type has not shipped yet (batch
    5 adds the `engineering` kind before batch 6 adds the package). The loader
    logs it and skips that pack; the server still starts.
    """


class ProblemType(Protocol):
    """The two things core needs from a problem type.

    Deliberately two, and deliberately named for what core asks rather than
    for what a type *is*. A type also has routing, settlement, advancement and
    file resolution -- those are wired at the composition point against
    `dispatch`'s own registries, and putting them here would create a second
    place that answers "what is this type".
    """

    def on_load(self, cur, *, pack, now: str) -> None:
        """The pack just loaded. Register your time events here."""

    def track_phases(self, cur, *, problem_id: str, now: str) -> dict[str, str]:
        """Per track: `ongoing`, `ending` or `ended`. Never `upcoming`.

        Per **track**, not per problem: a problem's tracks are separate
        contests (L48), and one can be over while another runs. Core folds the
        answers into one word for the problem (see `summarise`).
        """


@dataclass(frozen=True)
class Event:
    seq: int
    when: str
    problem_id: str
    callback: Callable[..., bool] = field(compare=False)


_types: dict[str, ProblemType] = {}
_scheduled: list[Event] = []
_next_seq = 0


def reset() -> None:
    """Forget every registration. Called by `lifecycle` before `load_all`.

    Not called from `problems.load_all`: `core` must not reach into this
    module on its own (模块划分 §五 keeps the dependency one-way). Startup is
    the composition point, so it is the one that empties the table.
    """
    global _next_seq
    _types.clear()
    _scheduled.clear()
    _next_seq = 0


def register(kind: str, problem_type: ProblemType) -> None:
    """Wire one kind to its type. Called by `create_app`, once per kind."""
    _types[kind] = problem_type


def registered(kind: str) -> bool:
    return kind in _types


def at(*, when: str, problem_id: str, callback: Callable[..., bool]) -> None:
    """Register `callback` to run when the clock reaches `when`."""
    global _next_seq
    _next_seq += 1
    _scheduled.append(Event(_next_seq, when, problem_id, callback))


def on_loaded(cur, *, pack, now: str) -> None:
    """The loader calls this for every pack that loaded.

    Raises `TypeUnavailable` for a kind with no type. The caller (`load_all`)
    catches it and skips that pack: a directory holding a pack whose type has
    not shipped yet must not stop the server from starting.
    """
    problem_type = _types.get(pack.kind)
    if problem_type is None:
        raise TypeUnavailable(pack.kind)
    problem_type.on_load(cur, pack=pack, now=now)


def pending() -> list[Event]:
    """Every registered event, in fire order. For tests and operator tooling."""
    return sorted(_scheduled, key=lambda event: (event.when, event.seq))


def fire_one(cur, *, event: Event, now: str) -> bool:
    """Run one event. Returns whether it is finished and should be dropped.

    Raises on failure: the caller owns the transaction and the decision to
    retry. This split exists so each event can commit on its own -- a batch
    `fire_due` in one transaction would let one type's exception roll back
    another type's completed work.
    """
    return bool(event.callback(cur, problem_id=event.problem_id, now=now))


def drop(event: Event) -> None:
    try:
        _scheduled.remove(event)
    except ValueError:
        # A callback that re-registered itself already removed this one.
        pass


# ── phases ───────────────────────────────────────────────────────────────────


def track_phases(cur, *, problem_id: str, now: str) -> dict[str, str]:
    """Every declared track's phase, as its problem type answers it.

    `upcoming` is answered here: it is pure clock arithmetic and no type has
    anything to add. Everything after `startsAt` is the type's answer, and a
    type that cannot answer does not take the problem list down with it --
    see `_validated`.
    """
    cur.execute("SELECT kind, starts_at, tracks FROM problems WHERE id=?",
                (problem_id,))
    row = cur.fetchone()
    if row is None:
        return {}
    kind, starts_at, tracks_json = row
    tracks = _declared_tracks(tracks_json)

    if now < starts_at:
        return {track: "upcoming" for track in tracks}

    problem_type = _types.get(kind)
    if problem_type is None:
        log.error("no problem type registered for kind %r (%s)", kind, problem_id)
        return {track: "ongoing" for track in tracks}

    try:
        answer = problem_type.track_phases(cur, problem_id=problem_id, now=now)
    except Exception:
        log.exception("kind %r raised answering phases for %s", kind, problem_id)
        return {track: "ongoing" for track in tracks}

    return _validated(answer, tracks, kind, problem_id)


def summarise(phases: list[str], starts_at: str, now: str) -> str:
    """Fold per-track phases into the one word a problem carries.

    The policy lives here, once, rather than in each type: "every track ended"
    is the same rule for every problem type, and two copies of it would drift.
    Core does not know *why* a track is ended; it only combines the answers.
    """
    if phases and all(phase == "ended" for phase in phases):
        return "ended"
    if now < starts_at:
        return "upcoming"
    if any(phase == "ending" for phase in phases):
        return "ending"
    return "ongoing"


def _validated(answer, tracks: dict[str, str], kind: str,
               problem_id: str) -> dict[str, str]:
    """Keep what the type said about declared tracks; demand known words.

    A type that returns a word we do not know, or omits a track, is a bug in
    that type. It is logged and that track reads `ongoing` -- **not** a 500,
    because `list_problems` asks this for every problem and one bad answer
    would blank the whole problem list.
    """
    good: dict[str, str] = {}
    for track in tracks:
        phase = answer.get(track)
        if phase not in PHASES:
            log.error("kind %r answered %r for %s/%s, which is not a phase",
                      kind, phase, problem_id, track)
            phase = "ongoing"
        good[track] = phase
    extra = set(answer) - set(tracks)
    if extra:
        log.error("kind %r answered for undeclared tracks %s on %s",
                  kind, sorted(extra), problem_id)
    return good


def _declared_tracks(tracks_json: str) -> list[str]:
    """Track ids from the problem row, falling back to the default.

    Same tolerance as `core.api._declared_tracks`: L31 permits editing the
    database directly, and one malformed row must not 500 the problem list.
    """
    import json

    from heurena_server.core import packs

    try:
        value = json.loads(tracks_json)
        ids = [item["id"] for item in value
               if isinstance(item, dict) and isinstance(item.get("id"), str)]
        if ids:
            return ids
    except (TypeError, ValueError, KeyError):
        pass
    return [packs.DEFAULT_TRACKS[0]["id"]]
