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
`advance.on_result` records that case as `evaluation_failed` through
`record_failure`; the submission never retries it.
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

#: The `reason` values that mean this case is the player's failure (§2.2).
#:
#: The judge reads `wait()`'s facts and writes the reason; these are the
#: strings all three engineering packs already emit for the fact statuses
#: §2.2 names:
#:
#:     cpu_exceeded / wall_exceeded / mem_exceeded -> limit:cpu / limit:wall / limit:memory
#:     nonzero_exit / signaled                    -> crashed
#:     exited cleanly at EOF with no answer       -> no_output (sum, ohjing), player_eof (gt3)
#:
#: A real answer never carries one of these: a wrong answer is `wrong_answer`,
#: `incomplete`, `dnf`, `no_valid_lap`, etc., and its zero is a real score
#: (X15). `tags` cannot be the signal -- the packs disagree on it (gt3 uses
#: `invalid`, sum uses `wrong`, ohjing uses the reason itself).
PLAYER_FAILURE_REASONS = frozenset({
    "limit:cpu", "limit:wall", "limit:memory",
    "crashed",
    "no_output", "player_eof",
})


def apply(cur, *, record_id: int, outcome: dict, now: str) -> None:
    """Store one case's score; then let `advance` decide what comes next.

    Two things happen, and the second is in `advance.on_result` because it is
    a different job: this function records the answer, the advancer tops the
    pipeline up and notices when the batch is finished.

    `outcome` is the judge's `{"score", "reason", "tags"}` (contract §九). It
    may be missing, malformed, negative or too large: every such case is
    `failed`, 0 points, no retry (X27). A case only scores when the answer is
    exactly what the contract asked for. `tags` is the exception -- it is an
    annotation, so a bad one is dropped and the case is scored anyway
    (`_tags_of`).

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
    if phase == store.PHASE_CONTEST and submission["status"] == "evaluation_failed":
        return

    if _evaluation_failed(outcome):
        mark_evaluation_failed(
            cur, submission_id=submission_id, phase=phase,
            case_index=case_index)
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
        tags=_tags_of(outcome))


def record_failure(cur, *, record_id: int) -> None:
    """A case whose evaluation failed with no outcome (`ok:false`).

    The platform failure is not the player's: the case is recorded as
    `evaluation_failed` with no score and no counter movement. A contest
    submission enters the terminal `evaluation_failed` state and stops
    issuing records; a system-test batch is left incomplete so it does not
    enter the final board.
    """
    located = store.case_index_of_record(cur, record_id)
    if located is None:
        return
    submission_id, case_index, phase = located
    mark_evaluation_failed(
        cur, submission_id=submission_id, phase=phase, case_index=case_index)


def mark_evaluation_failed(cur, *, submission_id: int, phase: str,
                           case_index: int) -> None:
    """Record one case as evaluation_failed and settle contest state."""
    _store_case(
        cur, submission_id=submission_id, phase=phase,
        case_index=case_index, verdict="evaluation_failed", score=0)
    if phase == store.PHASE_CONTEST:
        store.set_status(cur, submission_id, status="evaluation_failed")


def _store_case(cur, *, submission_id: int, phase: str, case_index: int,
                verdict: str, score: int,
                tags: list[str] | None = None) -> None:
    """Write the case row and bump the counters, unless it is a duplicate.

    `store.record_case` returns False for a case that already has a row -- a
    record reclaimed and re-dispatched, or the `ok:false` path racing a real
    result. The counters move only with the insert, so a duplicate cannot
    count twice. **The tag counts are inside that same guard**: they are
    counters too, and crediting them outside it would let one case's words be
    counted once per dispatch.
    """
    if not store.record_case(
            cur, submission_id, phase=phase, case_index=case_index,
            verdict=verdict, score=score):
        return
    if verdict == "evaluation_failed":
        return
    store.add_case_totals(
        cur, submission_id, phase=phase, score=score,
        failed=(verdict == "failed"))
    if tags:
        store.credit_tags(cur, submission_id, phase=phase, tags=tags)


def _evaluation_failed(outcome: object) -> bool:
    """Whether the judge marked this outcome as an evaluation failure."""
    if not isinstance(outcome, dict):
        return False
    return bool(outcome.get("evaluationFailed"))


def _tags_of(outcome: object) -> list[str]:
    """The pack's words from this answer, or `[]`.

    **A bad `tags` costs the tags, not the score.** `score` and `reason` are
    what a case is scored on (X27); `tags` is an optional annotation, so a judge
    that sends a string where a list belongs has said nothing countable about
    this case -- it has not failed to score it. The same argument that makes a
    missing `tags` legal makes a malformed one harmless.

    The whole list is dropped rather than filtered element by element: a value
    of the wrong shape means the judge and the contract disagree about what
    this field is, and picking out the elements that happen to be strings would
    invent a reading of an answer nobody wrote.

    A `failed` case keeps its words. It ran, and what it managed to say about
    the instance is a fact worth counting.
    """
    if not isinstance(outcome, dict):
        return []
    tags = outcome.get("tags")
    if not isinstance(tags, list):
        return []
    if not all(isinstance(tag, str) and tag for tag in tags):
        return []
    return tags


def _score_of(outcome: object) -> tuple[int, str]:
    """`(score, verdict)` from a judge's answer, or `(0, "failed")`.

    The contract's four conditions, all required for a score: `score` is an
    int, not a bool, in `[0, uint32::MAX]`; `reason` is a non-empty string.
    Anything else is a failed case, 0 points, no retry (X27). `bool` is refused
    explicitly because `True` is an `int` in Python and a judge that sent one
    meant something other than "one point".

    A valid answer whose reason is one of `PLAYER_FAILURE_REASONS` (the player
    was killed by a limit, crashed, or exited at EOF without answering) is
    `failed` with 0 points (§2.2). Everything else valid -- including a
    genuine zero -- is `ok` with its score.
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
    if reason in PLAYER_FAILURE_REASONS:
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
    Nothing is credited to `engineering_submission_stats`: the program never
    ran, so the probe's words describe the compiler, not an instance.
    """
    store.set_status(cur, submission["id"], status="compile_failed")
    store.set_compile_error(cur, submission["id"], compile_error[:4096])
    cur.execute(
        "UPDATE engineering_submissions SET cases_done=1"
        " WHERE id=? AND status='compile_failed'",
        (submission["id"],),
    )
