"""What one finished case makes possible: more work, or a finished submission.

Called by `dispatch.api.result` right after the handler, inside the same
transaction -- the same seam versus uses. `dispatch` fires it on both paths:
the `ok:true` path (a judge answered) and the `ok:false` path (the evaluation
died with no outcome). The second is why this function has to be able to record
a failure itself: a judge crash never reached `settle.apply`, and without a zero
written here the submission would sit in `evaluating` for ever (X27).

Three questions, in order, and the order matters:

1. **Is this a compile-failed probe?** Then mark CE, delete the still-`created`
   siblings, and stop. Nothing else is dispatched (X25).
2. **Was this a case with no result?** Write the zero before counting, so the
   submission can complete.
3. **How much of the batch is left?** Top the pipeline up to N=4 (X26); if every
   case has answered, close the submission out -- or, for a system batch,
   advance the system test.
"""

from __future__ import annotations

import logging

from heurena_server.engineering import judge, settle, store

log = logging.getLogger(__name__)


def on_result(cur, *, record_id: int, now: str, gate: int) -> None:
    """A case finished. Do what it makes possible, now (X26 / X25 / X23).

    `gate` is dispatch's scalar and is ignored: engineering's admission control
    is per submission (`judge.CONTEST_INFLIGHT`), not the versus match gate.
    It stays in the signature because `dispatch` calls every advancer the same
    way and a type that needs no gate is a normal type.

    A record with no engineering job is **ignored, not raised on**: another
    problem type shares `records`, and a stale registration must not roll back
    a settlement that already succeeded.
    """
    located = store.case_index_of_record(cur, record_id)
    if located is None:
        return
    submission_id, case_index, phase = located

    submission = store.submission(cur, submission_id)
    if submission is None:
        log.error("record %s maps to submission %s, which does not exist",
                  record_id, submission_id)
        return

    # 1. The probe. A contest case that came back compile-failed turns the
    #    whole submission CE; nothing more is dispatched.
    if phase == store.PHASE_CONTEST and submission["status"] == "compile_failed":
        _abandon(cur, submission=submission)
        return

    # 2. A failed evaluation wrote no case row. Record it as evaluation_failed
    #    so the submission or batch accounts for it. `settle.apply` already
    #    wrote a row for the paths it handled, and asking first is what stops
    #    this from overwriting a real result on those.
    if not store.has_case_result(
            cur, submission_id, phase=phase, case_index=case_index):
        settle.record_failure(cur, record_id=record_id)
        submission = store.submission(cur, submission_id) or submission

    if phase == store.PHASE_CONTEST and submission["status"] == "evaluation_failed":
        return

    if phase == store.PHASE_SYSTEM:
        _advance_system(cur, submission=submission, now=now)
    else:
        _advance_contest(cur, submission=submission, now=now)


# ── contest ──────────────────────────────────────────────────────────────────


def _advance_contest(cur, *, submission: dict, now: str) -> None:
    """Top the contest up; close it out when every seed has answered."""
    pack = _pack(submission["problem_id"])
    if pack is None:
        _close_without_pack(cur, submission=submission, now=now)
        return

    # Fill the pipeline back to N=4 (X26). This also handles the case where the
    # probe succeeded: seed 0 has a job, so top-up starts at seed 1.
    judge.top_up(cur, submission=submission, pack=pack, now=now)

    if _contest_complete(cur, submission=submission, pack=pack):
        _finish_contest(cur, submission=submission, now=now)


def _contest_complete(cur, *, submission: dict, pack) -> bool:
    """Every seed has a record and none is still out.

    "Every seed has a record" is the job count reaching `len(seeds)` -- cases
    are created densely and in order (`judge.create_records`), so the count is
    also the highest index reached. "None still out" is the in-flight count
    reaching zero.
    """
    if store.job_count(cur, submission["id"], phase=store.PHASE_CONTEST) < len(
            pack.seeds):
        return False
    return store.inflight(
        cur, submission["id"], phase=store.PHASE_CONTEST) == 0


def _finish_contest(cur, *, submission: dict, now: str) -> None:
    """Mark the contest run `done`, with the score summed from the detail.

    **The score written here is `SUM(engineering_case_results.score)`,** not
    the running counter `store.add_case_totals` maintained. The two are equal
    by construction, and the final write takes the sum so the board can never
    disagree with the detail it is computed from.

    Then the submission becomes eligible for the system test **if the contest
    has already ended** (its `endsAt` has passed): `type._start_system_test`
    skipped it because it was still evaluating, so this is where it gets its
    batch. Before `endsAt`, there is nothing to do -- the end-time event will
    pick it up.
    """
    if not store.set_status(cur, submission["id"], status="done"):
        return
    total = store.total_score(cur, submission["id"], phase=store.PHASE_CONTEST)
    cur.execute(
        "UPDATE engineering_submissions SET score=? WHERE id=?",
        (total, submission["id"]),
    )

    pack = _pack(submission["problem_id"])
    state = store.problem_state(cur, submission["problem_id"])
    if pack is None or state is None or pack.system_test is None:
        return
    if state["phase"] != "ending":
        return
    if not store.is_latest_non_ce(
            cur, submission["id"], ends_at=pack.ends_at):
        # Superseded by a later submission. The system test runs the *last*
        # non-CE program, and that later row has its own batch (or will get
        # one when its contest run finishes).
        return
    _give_system_batch(cur, submission=submission, pack=pack, now=now)


def _give_system_batch(cur, *, submission: dict, pack, now: str) -> None:
    """Queue and start one submission's system batch.

    The `mark_pending_system` guard (`st_status IS NULL`) is what makes this
    safe to call twice: the end-time event and the last contest settle can both
    reach here, and only the first gives the batch.
    """
    store.mark_pending_system(cur, submission["id"])
    refreshed = store.submission(cur, submission["id"])
    if refreshed is None or refreshed["st_status"] is None:
        return
    system_seeds = pack.system_test
    judge.create_records(
        cur,
        submission=refreshed,
        pack=pack,
        phase=store.PHASE_SYSTEM,
        seeds=system_seeds,
        now=now,
        limit=judge.SYSTEM_TEST_INFLIGHT,
    )


def _abandon(cur, *, submission: dict) -> None:
    """A compile-failed submission: delete what has not started, stop.

    **Only `created` records are deleted** (spec §二). A `dispatched` record may
    be running right now; deleting it would orphan an answer already on its way
    back from a sandbox. Those will settle as failed cases, which is harmless --
    the submission is CE and its score is never read.

    `status` is already `compile_failed` (the probe's `settle` set it), so this
    is purely the cleanup: the other seeds never get a record.
    """
    ids = store.uncreated_record_ids(
        cur, submission["id"], phase=store.PHASE_CONTEST)
    if ids:
        store.delete_records(cur, ids)


def _close_without_pack(cur, *, submission: dict, now: str) -> None:
    """The pack vanished mid-contest. Close the submission with what it has.

    The pack was loadable when the server started; losing it is a deployment
    mistake. `/work` would 500 on the next dispatch, so leaving the submission
    `evaluating` for ever is the wrong failure mode -- and the score so far is
    still a true partial sum. Logged loudly because the operator has to see it.
    """
    log.error(
        "pack for %s is unreadable; closing submission %s with its partial score",
        submission["problem_id"], submission["id"])
    store.set_status(cur, submission["id"], status="done")
    total = store.total_score(cur, submission["id"], phase=store.PHASE_CONTEST)
    cur.execute(
        "UPDATE engineering_submissions SET score=?,"
        " cases_done=MAX(cases_done, (SELECT COUNT(*) FROM"
        " engineering_case_results WHERE submission_id=? AND phase='contest'))"
        " WHERE id=?",
        (total, submission["id"], submission["id"]),
    )


# ── system test ──────────────────────────────────────────────────────────────


def _advance_system(cur, *, submission: dict, now: str) -> None:
    """Top the system batch up; mark the submission's system run done.

    The problem's `ending -> ended` transition is **not** here: that is what
    the end-time event polls (`type.on_end`), because it is a per-problem
    question and a per-case function should not be the one to answer it. When
    the last case of the last submission lands, the next tick's `on_end` sees
    no records out and freezes the board -- a delay of at most one tick, which
    the interface's `running`/`done` distinction already covers.
    """
    pack = _pack(submission["problem_id"])
    if pack is None or pack.system_test is None:
        store.finish_system_test(cur, submission["id"])
        return

    if submission["status"] == "evaluation_failed":
        return
    judge.top_up_system(cur, submission=submission, pack=pack, now=now)

    system_seeds = pack.system_test
    if store.job_count(cur, submission["id"], phase=store.PHASE_SYSTEM) < len(
            system_seeds):
        return
    if store.inflight(cur, submission["id"], phase=store.PHASE_SYSTEM) != 0:
        return
    if store.has_evaluation_failed(
            cur, submission["id"], phase=store.PHASE_SYSTEM):
        return
    if store.case_result_count(
            cur, submission["id"], phase=store.PHASE_SYSTEM,
            verdicts=("ok", "failed")) != len(system_seeds):
        return

    total = store.total_score(cur, submission["id"], phase=store.PHASE_SYSTEM)
    cur.execute(
        "UPDATE engineering_submissions SET st_score=?, st_status='done'"
        " WHERE id=?",
        (total, submission["id"]),
    )


# ── helpers ──────────────────────────────────────────────────────────────────


def _pack(problem_id: str):
    """The pack on disk, or None. Re-read every time -- see `type._pack`."""
    from heurena_server.engineering import type as engineering_type

    return engineering_type.pack_of(problem_id)
