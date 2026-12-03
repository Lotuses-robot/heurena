"""What one engineering case's result means.

Called by `dispatch.api.result` after `records.finish` has confirmed the key is
current, inside the same transaction. `record_id` is therefore known valid; the
question here is only "which submission and which case, and how many points".

**Unlike versus, a bad answer is not an unusable outcome.** X27: an engineering
judge that returns something off-contract means *this case scores zero*, not
"this evaluation cannot be settled". So `apply` never raises `UnusableOutcome`.
For versus a bad outcome is "the game cannot be judged"; for engineering it is
"this instance scored nothing", which is a result.

**`ok:false` never reaches here.** `dispatch.api._failed` does not call the
handler: a judge that crashed or was wall-killed produces no outcome at all.
`advance.on_result` is what writes the zero for that case (X27 says "failure is
not retried", and the missing result has to be recorded somewhere or the
submission never finishes).
"""

from __future__ import annotations

import logging

from heurena_server.engineering import store

log = logging.getLogger(__name__)

#: The largest score one case may report. `uint32::MAX`, from contract §九:
#: the score is a uint32, and a judge that sends more is off-contract. Refused
#: rather than clamped -- a number that large is a unit error, and silently
#: accepting it would put an absurd total on the board.
MAX_CASE_SCORE = 2**32 - 1


def apply(cur, *, record_id: int, outcome: dict, now: str) -> None:
    """Store one case's score; then let `advance` decide what comes next.

    Two things happen, and the second is in `advance.on_result` because it is
    a different job: this function records the answer, the advancer tops the
    pipeline up and notices when the batch is finished.

    `outcome` is the judge's `{"score", "reason", "tags"}` (contract §九). It
    may be missing, malformed, negative or too large: every such case is
    `failed`, 0 points, no retry (X27). A case only scores when the answer is
    exactly what the contract asked for.

    The one exception to "bad outcome means zero" is **a compile failure**,
    which is not a case score at all: it means the program does not build, so
    every case will fail and the submission is CE (X25). It is carried in the
    outcome as `compileFailed` -- see `_compile_failure` -- because that is the
    only channel the driver and judge share.
    """
    located = store.case_index_of_record(cur, record_id)
    if located is None:
        # A record with no engineering job. Another problem type shares
        # `records`, or this is a hand-edited row. Nothing to settle; raising
        # would roll back a finish that already succeeded.
        return
    submission_id, case_index, phase = located

    submission = store.submission(cur, submission_id)
    if submission is None:
        log.error("record %s maps to submission %s, which does not exist",
                  record_id, submission_id)
        return

    compile_error = _compile_failure(outcome)
    if compile_error is not None and phase == store.PHASE_CONTEST:
        _mark_compile_failed(
            cur, submission=submission, compile_error=compile_error)
        return

    score, verdict = _score_of(outcome)
    _store_case(
        cur, submission_id=submission_id, phase=phase,
        case_index=case_index, verdict=verdict, score=score,
        data=outcome.get("data") if isinstance(outcome, dict) else None)


def record_failure(cur, *, record_id: int) -> None:
    """A case whose evaluation failed with no outcome (`ok:false`).

    `dispatch.api._failed` settles the record and calls the advancer; the
    advancer calls this to write the zero, because the submission has to
    account for the case or it never finishes (X27). The seed is fixed, so a
    re-dispatch would be the same input, but X27 says this one is the
    submission's problem, not the machine's: zero, not a retry.

    No `data`: there was no outcome to carry one. A case that ran and produced
    nothing has a score and no rendering material, which is what the data
    endpoint's 404 says.
    """
    located = store.case_index_of_record(cur, record_id)
    if located is None:
        return
    submission_id, case_index, phase = located
    _store_case(
        cur, submission_id=submission_id, phase=phase,
        case_index=case_index, verdict="failed", score=0)


def _store_case(cur, *, submission_id: int, phase: str, case_index: int,
                verdict: str, score: int, data: object = None) -> None:
    """Write the case row and bump the counters, unless it is a duplicate.

    `store.record_case` returns False for a case that already has a row -- a
    record reclaimed and re-dispatched, or the `ok:false` path racing a real
    result. The counters move only with the insert, so a duplicate cannot
    count twice.

    **The data row is written here, right after the score row, in the same
    transaction** (X52). Writing it only when `record_case` won the race keeps
    `data` first-wins with its score, and the order (score row first) means no
    reader can see data for a case that has no result. The data insert itself
    is `ON CONFLICT DO NOTHING`, so a duplicate data write after a duplicate
    score write would be harmless even if the guard above were removed.
    """
    if not store.record_case(
            cur, submission_id, phase=phase, case_index=case_index,
            verdict=verdict, score=score):
        return
    if data is not None:
        store.record_case_data(
            cur, submission_id, phase=phase, case_index=case_index, data=data)
    store.add_case_totals(
        cur, submission_id, phase=phase, score=score,
        failed=(verdict == "failed"))


def _score_of(outcome: object) -> tuple[int, str]:
    """`(score, verdict)` from a judge's answer, or `(0, "failed")`.

    The contract's four conditions, all required for a score: `score` is an
    int, not a bool, in `[0, uint32::MAX]`; `reason` is a non-empty string.
    Anything else is a failed case, 0 points, no retry (X27). `bool` is refused
    explicitly because `True` is an `int` in Python and a judge that sent one
    meant something other than "one point".
    """
    if not isinstance(outcome, dict):
        return 0, "failed"
    score = outcome.get("score")
    reason = outcome.get("reason")
    if (not isinstance(score, int) or isinstance(score, bool)
            or score < 0 or score > MAX_CASE_SCORE):
        return 0, "failed"
    if not isinstance(reason, str) or not reason:
        return 0, "failed"
    return score, "ok"


def _compile_failure(outcome: object) -> str | None:
    """The compiler's message if this outcome is a compile failure, else None.

    **The measurement that made this a field, not a convention.** Contract §九
    gives an engineering judge exactly `score`/`reason`/`tags` -- there is no
    `compile_failed` outcome, and there cannot be: a compile failure is not one
    case scoring zero, it is the program never running (X25). So the type has
    to read it off *something*, and the two real producers are:

    * the driver, which writes `{"result": "a_violation", "reason":
      "compile_failed", "compileFailed": {...}}` when a judge lets
      `CompileFailed` escape (契约-work §2.2); and
    * a judge that catches it and follows §九 to the letter, which has nowhere
      to put the signal and so cannot report CE at all.

    The first is what real packs do (the author guide recommends catching it to
    add wording, and both versions carry the marker), so the marker is
    **`compileFailed` non-empty**, plus `reason == "compile_failed"` as the
    driver-only spelling. A pack that reports neither is scored case by case,
    which is correct but wasteful -- the spec's open question, recorded in the
    batch report.
    """
    if not isinstance(outcome, dict):
        return None
    marker = outcome.get("compileFailed")
    if isinstance(marker, dict) and marker:
        # `{side: stderr}`. `main` is the only side; any non-empty value is
        # the signal. The text is what the author sees.
        return next((str(text) for text in marker.values() if text), "")
    if outcome.get("reason") == "compile_failed":
        return ""
    return None


def _mark_compile_failed(cur, *, submission: dict, compile_error: str) -> None:
    """A probe said the code does not build. CE now; `advance` cleans up.

    The delete of any still-`created` siblings is `advance`'s job, not this
    function's: settling is "what this result means", and "delete the other
    records" is a pipeline decision. Keeping them apart is what lets the
    deletion live beside the top-up that would otherwise recreate them.

    `cases_done` is set to 1 (the probe ran and failed); the score stays 0.
    """
    store.set_status(cur, submission["id"], status="compile_failed")
    store.set_compile_error(cur, submission["id"], compile_error[:4096])
    cur.execute(
        "UPDATE engineering_submissions SET cases_done=1"
        " WHERE id=? AND status='compile_failed'",
        (submission["id"],),
    )
