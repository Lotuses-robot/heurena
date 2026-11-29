"""Turning one submission into records: the probe (X25) and the limit (X26).

Engineering is "one submission, N instances": each seed in the pack is one
`records` row with that exact seed, so every player runs the same inputs and
the scores are comparable (X14). This module creates those rows -- a batch for
a contest run, a batch for a system-test run -- and decides how many may be in
flight.

**It does not settle anything.** A record's result comes back through
`settle.apply`, and whether the submission is finished comes from
`advance.on_result`. This module's whole job is the write side of "which
records exist".
"""

from __future__ import annotations

import logging

from heurena_server.dispatch import record as records
from heurena_server.engineering import store

log = logging.getLogger(__name__)

#: How many of one submission's records may be in flight at once (X26).
#:
#: Four is the number the sandbox's parallel-spawn design was measured
#: against; the platform half of the constraint is that a single submission's
#: 150 cases must not crowd out everyone else's first case. The limit is
#: enforced here, in this package, and not in `dispatch.claim`, which knows
#: nothing about submissions (X26 says so in as many words).
CONTEST_INFLIGHT = 4

#: How many system-test records one submission may have in flight.
#:
#: The same 4. It is a separate constant rather than reusing
#: `CONTEST_INFLIGHT` because the two phases could be tuned apart -- a system
#: test runs after the contest and may be allowed more -- and a direct alias
#: would make that a code change in two places.
SYSTEM_TEST_INFLIGHT = 4

#: Players one engineering evaluation runs. **One.**
#:
#: Not a versus `PLAYERS`. The `/work` contract still requires a `players`
#: block keyed by side, so the single player travels as side `a`
#: (`engineering/resolve.py`); this number is what `maxPlayers` reports so the
#: driver admits exactly one box.
PLAYERS = 1

#: The record filename. The suffix carries the language to the judge exactly
#: the way versus's `player_a.<suffix>` does -- `dispatch` must not import a
#: problem type, so a filename is the only channel the language has.
#:
#: **Named `main`, not `player_a`.** Engineering has no sides; calling its one
#: program a player would carry versus's vocabulary into a type that has no
#: opponents. The resolver still hands it to the driver as side `a`, because
#: that is what the driver's single-player contract calls it.
SUFFIX = {"python": ".py", "cpp": ".cpp", "c": ".c"}


def main_filename(language: str) -> str:
    """`python` -> `main.py`. The language is part of the record's identity."""
    try:
        return f"main{SUFFIX[language]}"
    except KeyError:
        raise KeyError(
            f"no filename suffix for language {language!r}; SUFFIX has "
            f"{sorted(SUFFIX)} -- update it beside versus/advance.SUFFIX"
        ) from None


def create_records(
    cur,
    *,
    submission: dict,
    pack,
    phase: str,
    seeds: tuple[str, ...],
    now: str,
    limit: int,
) -> list[int]:
    """Create up to `limit` records for `submission`, one per not-yet-run seed.

    Called at submission time (`phase='contest'`) and at system-test start
    (`phase='system'`). Returns the ids created.

    **Two things this is not:** it is not "create all N at once", and it is not
    unconditional. It creates only the seeds that have no job row yet, and only
    until the in-flight count reaches `limit`. That makes it a `top_up`, not a
    batch insert, and it means the caller can call it again after every settle
    to keep the pipeline full (X26) without ever double-creating a case.

    **The probe is the caller's cut of the seed list, not a branch here.** X25's
    compile probe is "the first record is seed 0; if it fails, do not create the
    rest". A caller that wants that behaviour passes `seeds[:1]` first, then
    the rest once the probe has answered. `judge.start_contest` below is that
    caller.

    **Cases are created in ascending index order**, which is why the next
    index is `job_count` and not a scan. A hole would break that shortcut, and
    only one path makes holes (`store.delete_records` on a compile failure,
    after which nothing tops up again). See `store.job_count`.
    """
    language = submission["language"]
    filename = main_filename(language)
    # A reference, not the code (L63, and engineering's copy of the rule in
    # `engineering/resolve.py`). The code lives in
    # `engineering_submissions` once and every record points at it.
    files = {filename: {"submissionId": submission["id"]}}

    submission_id = submission["id"]
    next_index = store.job_count(cur, submission_id, phase=phase)
    in_flight = store.inflight(cur, submission_id, phase=phase)

    created: list[int] = []
    while next_index < len(seeds) and in_flight < limit:
        record_id = records.create(
            cur,
            problem_id=submission["problem_id"],
            seed=seeds[next_index],
            files=files,
            players=PLAYERS,
            now=now,
        )
        store.add_job(cur, submission_id=submission_id,
                      record_id=record_id, case_index=next_index, phase=phase)
        created.append(record_id)
        next_index += 1
        in_flight += 1
    return created


def start_contest(cur, *, submission: dict, pack, now: str) -> list[int]:
    """The first dispatch for a fresh contest submission: the probe only.

    X25: **one record**, seed 0. If it comes back `compile_failed`, `settle`
    marks the submission CE and `advance` deletes the probe's still-`created`
    siblings -- of which there are none, because none were created. If it
    succeeds, `advance.on_result` tops the rest up to `CONTEST_INFLIGHT`.

    The saving is the whole point: a code that does not build would otherwise
    occupy 150 sandbox slots just to fail 150 compiles.
    """
    if not pack.seeds:
        # A pack with no seeds cannot be evaluated. `load_pack` refuses it, so
        # this is a hand-edited database or a pack that changed under us.
        # Marking the submission CE is wrong (the code is fine); leaving it
        # `evaluating` for ever is worse. It is a platform bug, and the log is
        # the only place it can be said.
        log.error("submission %s on %s has no seeds to run",
                  submission["id"], submission["problem_id"])
        return []
    return create_records(
        cur,
        submission=submission,
        pack=pack,
        phase=store.PHASE_CONTEST,
        seeds=pack.seeds[:1],
        now=now,
        limit=CONTEST_INFLIGHT,
    )


def top_up(cur, *, submission: dict, pack, now: str) -> list[int]:
    """Fill the contest pipeline back up to `CONTEST_INFLIGHT`.

    Called by `advance.on_result` after every settle. It is idempotent: a
    submission already at the limit, or with every seed run, creates nothing.
    The probe is not special here -- once seed 0 has a job row, this creates
    seeds 1, 2, 3 in order.
    """
    return create_records(
        cur,
        submission=submission,
        pack=pack,
        phase=store.PHASE_CONTEST,
        seeds=pack.seeds,
        now=now,
        limit=CONTEST_INFLIGHT,
    )


def top_up_system(cur, *, submission: dict, pack, now: str) -> list[int]:
    """The same, for the system-test batch."""
    if pack.system_test is None:
        return []
    system_seeds, _timeout = pack.system_test
    return create_records(
        cur,
        submission=submission,
        pack=pack,
        phase=store.PHASE_SYSTEM,
        seeds=system_seeds,
        now=now,
        limit=SYSTEM_TEST_INFLIGHT,
    )
