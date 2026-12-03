"""Engineering as a problem type: the two things core asks, and the end-time event.

`core/events.py` declares the seam: core knows *when*, a type knows *what*.
This module is engineering's answer. It is separate from `engineering/api.py`
for the same reason `versus/type.py` is separate from `versus/api.py`: time
callbacks are not user-facing API, and `api.py`'s contract is that every
function there is thin and reads a session -- neither holds for a system test.

**Engineering stores its own phase** (X29), unlike versus. A row in
`engineering_problem_state` is the only "the contest is over" marker; no row
means "still on". That is deliberate: deriving the phase from "does any
snapshot exist" is the bug versus still carries (a zero-row freeze reads
`ongoing` for ever), and engineering's wind-down can take hours, so it needs a
place to record how far it got.

**The system test runs on the clock, not on a request.** `on_load` registers
an event at `ends_at`; every tick after that, `on_end` is called, and it
answers `True` only once the board is frozen. That is the whole reason
`core.events` callbacks return a bool.

**Restart safety is one transaction.** `_start_system_test` writes the phase
row *and* creates every system record in the same transaction (X41). The phase
row is the only "already started" marker, and it cannot exist without the
records that go with it -- so a restart either redoes both or neither.
"""

from __future__ import annotations

import logging

from heurena_server.core import clock, events
from heurena_server.core import packs as packs_module
from heurena_server.engineering import judge, store

log = logging.getLogger(__name__)

#: What this type answers to in `problems.kind` and in the registries.
KIND = "engineering"

#: How long the whole system test may run past `endsAt` when the pack does not
#: declare `systemTest.timeoutMs` (X46).
#:
#: Six hours is the AHC-shaped number: a 3000-case re-run at a few seconds per
#: case against a handful of sandboxes. Too short and a slow-but-healthy run is
#: cut off; there is no correct value, only a bound that stops the platform
#: sitting in `ending` for ever when every sandbox is gone. A pack that knows
#: better declares its own.
DEFAULT_SYSTEM_TEST_TIMEOUT_SECONDS = 6 * 60 * 60


def on_load(cur, *, pack, now: str) -> None:
    """Register the system test for this problem's end time.

    One event per problem, keyed to `pack.ends_at` and not to the pack object,
    so the callback takes everything from the event and a re-load cannot
    accumulate closure-bound copies of it.

    A pack with no `systemTest` block still gets the event: `on_end` is what
    marks the problem `ended` and freezes the final board from the contest
    results, which happens even when there is no second batch (contract §七's
    `absent` -- the live ladder *is* the final one).
    """
    events.at(when=pack.ends_at, problem_id=pack.id, callback=on_end)


def on_end(cur, *, problem_id: str, now: str) -> bool:
    """Start the system test if needed; answer whether the wind-down is done.

    The state machine, and why each branch exists:

        no row                  -> start it, answer False (nothing done yet)
        phase == 'ended'        -> True (this event is finished)
        every case answered     -> freeze, answer True
        deadline passed         -> freeze what we have, answer True (X46)
        anything else           -> False (still running; ask next tick)

    `phase == 'ended'` is checked first so a crash after `_finish` cannot make
    the event run a second time: `_finish` writes `ended` last, inside the same
    transaction as the freeze.
    """
    state = store.problem_state(cur, problem_id)
    if state is None:
        _start_system_test(cur, problem_id=problem_id, now=now)
        return False

    if state["phase"] == "ended":
        return True

    if _system_test_done(cur, problem_id=problem_id):
        _finish(cur, problem_id=problem_id, now=now)
        return True

    deadline = state["system_test_deadline_at"]
    if deadline is not None and now >= deadline:
        # X46. Every sandbox could be offline; without this the problem would
        # read `ending` for ever. Cases that never came back simply have no
        # row in `engineering_case_results` -- their score is *missing*, not
        # zero, and the final board is built from what did arrive.
        log.warning(
            "system test for %s passed its deadline %s; freezing what is in",
            problem_id, deadline)
        _finish_early(cur, problem_id=problem_id, now=now)
        return True

    return False


def track_phases(cur, *, problem_id: str, now: str) -> dict[str, str]:
    """Per track: `ongoing` before `endsAt`, then the stored phase.

    `upcoming` never appears here -- core answers that from `startsAt` and
    never calls a type for it. A problem with no `engineering_problem_state`
    row reads `ongoing`, which is also what an unknown problem id gets: core
    validates the answer against the tracks it declared, so a stray key here
    would be logged and dropped rather than rendered.
    """
    cur.execute("SELECT tracks FROM problems WHERE id=?", (problem_id,))
    row = cur.fetchone()
    if row is None:
        return {}
    state = store.problem_state(cur, problem_id)
    phase = "ongoing" if state is None else state["phase"]
    return {track: phase for track in _track_ids(row[0])}


# ── starting ─────────────────────────────────────────────────────────────────


def _start_system_test(cur, *, problem_id: str, now: str) -> None:
    """Write the phase row and create every system record, atomically.

    **This is the whole of restart safety (X41).** The phase row is the only
    marker that the test has started, and it is written in the same
    transaction as the records that go with it. Split into two transactions,
    a restart between them would either (a) see the row and never create the
    records -- 3000 cases silently skipped -- or (b) create the records and
    crash before the row, then create them again on the next boot. One
    transaction makes both impossible: the caller (`scheduler.fire_one`) owns
    it, and a raise leaves neither behind.
    """
    pack = pack_of(problem_id)
    if pack is None:
        # The problem row exists but the pack is gone from disk. Nothing can be
        # dispatched anyway (`/work` would 500), so the honest move is to mark
        # the wind-down done with no records rather than sit in `ending`.
        log.error("system test for %s: the pack is unreadable", problem_id)
        _write_state(cur, problem_id=problem_id, now=now, deadline=now)
        cur.execute(
            "UPDATE engineering_problem_state SET phase='ended',"
            " system_test_done_at=? WHERE problem_id=?", (now, problem_id))
        return

    timeout_seconds = _timeout_seconds(pack)
    deadline = clock.plus(now, seconds=timeout_seconds)

    # 1. The marker. Written first, in this transaction, so the "already
    #    started" test and the work it announces cannot disagree.
    _write_state(cur, problem_id=problem_id, now=now, deadline=deadline)

    # 2. The work: each player's last non-CE submission made **before
    #    `endsAt`**, re-run on the system seeds. A submission after the end
    #    time is not re-run (X19) -- that rule is what this `submitted_at`
    #    bound enforces; it is the same cut the final board makes. A player
    #    whose last non-CE row predates `endsAt` but is still `evaluating` has
    #    no system batch yet: `advance.on_result` gives them one when their
    #    contest run finishes, which is what the interface calls `scheduled`.
    #
    #    `systemTest` absent means the live board is the final board, so there
    #    is nothing to create and `_finish` is still right.
    if pack.system_test is None:
        return

    system_seeds, _declared_timeout = pack.system_test
    # **Every track, not `pack.tracks[0]`.** Both tracks share the same seed
    # list and the same end time, but each has its own players and its own
    # final board (`engineering_final` is keyed by problem AND track). Walking
    # only the first track left everyone on a second track with no system
    # batch -- `_system_test_done` would call the whole problem finished as
    # soon as track one drained, and `_finish` would publish an empty board
    # for the other. X20 revised 2026-11-29.
    for track_id in _pack_track_ids(pack):
        for submission in store.last_non_ce_per_player(
                cur, problem_id=problem_id, track=track_id,
                submitted_at_or_before=pack.ends_at):
            if submission["status"] != "done":
                # Still being evaluated at `endsAt`. `advance.on_result` will
                # queue and start its system batch when the contest run
                # finishes; touching `st_status` here would race that path.
                continue
            store.mark_pending_system(cur, submission["id"])
            judge.create_records(
                cur,
                submission=submission,
                pack=pack,
                phase=store.PHASE_SYSTEM,
                seeds=system_seeds,
                now=now,
                limit=judge.SYSTEM_TEST_INFLIGHT,
            )


def _pack_track_ids(pack) -> list[str]:
    """The pack's track ids, in declaration order.

    Named apart from `_track_ids_of(cur, problem_id)` on purpose: that one
    reads the stored `problems.tracks` JSON, this one reads the pack object
    already in hand. Two different sources, and a shadowed name would make the
    system test read the wrong one without any error.
    """
    return [track["id"] for track in pack.tracks]


def _write_state(cur, *, problem_id: str, now: str, deadline: str) -> None:
    cur.execute(
        "INSERT INTO engineering_problem_state"
        " (problem_id, phase, system_test_started_at, system_test_deadline_at)"
        " VALUES (?, 'ending', ?, ?)",
        (problem_id, now, deadline),
    )


def _timeout_seconds(pack) -> int:
    """How long the system test may run past `endsAt` (X46).

    The pack's `systemTest.timeoutMs` when it declares one, otherwise the
    default. Milliseconds in the pack, seconds to the clock -- the conversion
    lives here so no caller has to know which unit it holds.
    """
    if pack.system_test is None:
        return DEFAULT_SYSTEM_TEST_TIMEOUT_SECONDS
    _seeds, timeout_ms = pack.system_test
    if timeout_ms is None:
        return DEFAULT_SYSTEM_TEST_TIMEOUT_SECONDS
    return max(1, timeout_ms // 1000)


def _system_test_done(cur, *, problem_id: str) -> bool:
    """Whether every system record for every eligible submission has answered.

    Two conditions, both required:

    * every eligible submission's system batch was created (a submission that
      was still `evaluating` when `endsAt` passed is not eligible until its
      contest run finishes -- see `advance`), and
    * none of those records is still `created` or `dispatched`.

    A submission with no batch at all reads as done: either it has no
    `systemTest` seeds to run or it was not eligible, and neither is something
    the clock can wait for.

    **Also requires that no eligible submission is still `evaluating`.** A
    player who submitted 30 seconds before `endsAt` and is still being scored
    must not have the problem frozen out from under them: their system batch
    does not exist yet, so a query over `engineering_jobs` alone would say
    "done" and `_finish` would publish a board without them. The interface
    calls this state `scheduled` -- ended, waiting for the last submission to
    finish being evaluated.
    """
    cur.execute(
        "SELECT COUNT(*) FROM engineering_jobs j"
        "  JOIN records r ON r.id = j.record_id"
        " WHERE j.phase='system'"
        "   AND r.problem_id=?"
        "   AND r.state IN ('created','dispatched')",
        (problem_id,),
    )
    if cur.fetchone()[0] != 0:
        return False

    cur.execute(
        "SELECT COUNT(*) FROM engineering_submissions"
        " WHERE problem_id=? AND status='evaluating'",
        (problem_id,),
    )
    return cur.fetchone()[0] == 0


# ── finishing ───────────────────────────────────────────────────────────────


def _finish(cur, *, problem_id: str, now: str) -> None:
    """Freeze every track's final board, then mark the problem ended.

    **Freeze first, mark second.** If it were the other way round, a crash
    between them would leave `phase='ended'` with an empty final board -- the
    frontend showing "finished" and nothing in it. This way the worst case is
    `phase='ending'` with a board that is already written, and the next tick
    retries `freeze_final`, which is idempotent (`INSERT ... ON CONFLICT DO
    NOTHING`).
    """
    for track in _track_ids_of(cur, problem_id):
        store.freeze_final(cur, problem_id=problem_id, track=track, now=now)
    cur.execute(
        "UPDATE engineering_problem_state SET phase='ended',"
        " system_test_done_at=? WHERE problem_id=?",
        (now, problem_id),
    )


def _finish_early(cur, *, problem_id: str, now: str) -> None:
    """The deadline passed with cases still out. Close out what we have (X46).

    Submissions still `pending` or `running` become `done` with whatever
    partial score they earned. A case with no row is a case with no result --
    not a zero -- so the final board is smaller for everyone who did not
    finish, which is the honest answer to "the sandbox never came back".
    """
    cur.execute(
        "UPDATE engineering_submissions SET st_status='done'"
        " WHERE problem_id=? AND st_status IN ('pending','running')",
        (problem_id,),
    )
    _finish(cur, problem_id=problem_id, now=now)


# ── helpers ─────────────────────────────────────────────────────────────────


def pack_of(problem_id: str):
    """The pack on disk, or None when it is unreadable.

    Read through `core.api`'s problems directory. The pack is needed at
    `ends_at` -- hours after startup -- and again on every settle, so it is
    re-read rather than cached: a pack edited during the contest must take
    effect on the next read, or the fixed seeds X14 relies on would silently be
    the old ones.

    Shared with `advance` (which needs the seed count) through this name rather
    than a second copy: a pack read that drifted between the two would produce
    a different number of cases than the event that started them.
    """
    try:
        return packs_module.load_pack(
            f"{_problems_dir()}/{problem_id}")
    except packs_module.LoadError:
        return None


def _problems_dir() -> str:
    """Where the packs live, from `core.api`'s one setting.

    Read at call time, not import time: `core.api._problems_dir` starts as
    `"/"` and `create_app` sets it, so capturing it in a module global here
    would keep the default.
    """
    from heurena_server.core import api as core_api

    return core_api._problems_dir


def _track_ids(tracks_json: str) -> list[str]:
    """The declared track ids, tolerating a hand-edited row (L31)."""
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


def _track_ids_of(cur, problem_id: str) -> list[str]:
    cur.execute("SELECT tracks FROM problems WHERE id=?", (problem_id,))
    row = cur.fetchone()
    return _track_ids(row[0]) if row is not None else []
