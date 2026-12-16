"""The engineering tables' queries, in one place.

Like `versus/store.py`, this is the data layer: it stores and reads the rows
and returns plain dicts. It does not know what a phase is, when a system test
starts, or what an HTTP status code means -- those belong to `api.py` and
`type.py`.

Everything here takes a cursor; the caller owns the transaction.
"""

from __future__ import annotations

import hashlib

#: The two phases a case can belong to. In one constant because it is the
#: vocabulary of `engineering_case_results.phase` and `engineering_jobs.phase`,
#: and a third spelling anywhere would be a silent filter that matches nothing.
PHASE_CONTEST = "contest"
PHASE_SYSTEM = "system"


def code_hash(code: str) -> str:
    """sha256 of the source, hex. Full length: the client slices if it wants to."""
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def size_bytes(code: str) -> int:
    """The source's UTF-8 length -- what `code_max_bytes` limits.

    A function rather than SQL's `LENGTH()`, which counts characters and
    would report a smaller number for a file that admitted itself on bytes.
    """
    return len(code.encode("utf-8"))


# ── submissions ─────────────────────────────────────────────────────────────


def submit(
    cur,
    *,
    user_id: int,
    problem_id: str,
    track: str,
    code: str,
    language: str,
    now: str,
) -> int:
    """Insert one submission row in `evaluating`. Returns its id.

    **No replacement.** Every submission is a separate evaluation input and
    nothing is deactivated (X9): the previous row stays, keeps its score, and
    stays readable through `list_submissions`.
    """
    cur.execute(
        "INSERT INTO engineering_submissions"
        " (user_id, problem_id, track, code, code_hash, size_bytes, language,"
        "  submitted_at, status, cases_done, cases_failed, score)"
        " VALUES (?,?,?,?,?,?,?,?,'evaluating',0,0,0)",
        (user_id, problem_id, track, code, code_hash(code), size_bytes(code),
         language, now),
    )
    return cur.lastrowid


#: Every column `_submission_row` reads, in one place so the two queries that
#: produce a submission cannot drift in column order.
_SUBMISSION_COLUMNS = (
    "id, user_id, problem_id, track, code_hash, size_bytes, language,"
    " submitted_at, status, cases_done, cases_failed, score,"
    " st_status, st_cases_done, st_cases_failed, st_score, compile_error"
)


def submission(cur, submission_id: int) -> dict | None:
    """One submission row, or None. Never returns the source code.

    `code_hash` identifies it; a caller that wants the program's identity has
    everything here, and one that wants the bytes is not this layer's caller.
    """
    cur.execute(
        f"SELECT {_SUBMISSION_COLUMNS} FROM engineering_submissions WHERE id=?",
        (submission_id,),
    )
    row = cur.fetchone()
    return None if row is None else _submission_row(row)


def _submission_row(row) -> dict:
    (submission_id, user_id, problem_id, track, digest, size, language,
     submitted_at, status, cases_done, cases_failed, score,
     st_status, st_cases_done, st_cases_failed, st_score,
     compile_error) = row
    return {
        "id": submission_id,
        "user_id": user_id,
        "problem_id": problem_id,
        "track": track,
        "code_hash": digest,
        "size_bytes": size,
        "language": language,
        "submitted_at": submitted_at,
        "status": status,
        "cases_done": cases_done,
        "cases_failed": cases_failed,
        "score": score,
        "st_status": st_status,
        "st_cases_done": st_cases_done,
        "st_cases_failed": st_cases_failed,
        "st_score": st_score,
        "compile_error": compile_error,
    }


def latest_submission(cur, *, user_id: int, problem_id: str,
                      track: str) -> dict | None:
    """This player's newest submission, CE included.

    Used by the `code_unchanged` check, which must compare against the last
    row *whatever its status*: submitting the same broken code twice should
    be refused rather than recompiled.
    """
    cur.execute(
        f"SELECT {_SUBMISSION_COLUMNS} FROM engineering_submissions"
        " WHERE user_id=? AND problem_id=? AND track=?"
        " ORDER BY id DESC LIMIT 1",
        (user_id, problem_id, track),
    )
    row = cur.fetchone()
    return None if row is None else _submission_row(row)


def current_submission(cur, *, user_id: int, problem_id: str,
                       track: str) -> dict | None:
    """The submission the ladder would use: the newest valid one (X16).

    Compile failures and evaluation failures never reach the board, so the
    current submission skips both. None when every submission is one of those
    or there are none.
    """
    cur.execute(
        f"SELECT {_SUBMISSION_COLUMNS} FROM engineering_submissions"
        " WHERE user_id=? AND problem_id=? AND track=?"
        "   AND status NOT IN ('compile_failed','evaluation_failed')"
        " ORDER BY id DESC LIMIT 1",
        (user_id, problem_id, track),
    )
    row = cur.fetchone()
    return None if row is None else _submission_row(row)


def evaluating_submission(cur, *, user_id: int, problem_id: str,
                          track: str) -> dict | None:
    """This player's submission still being evaluated, if any (X21).

    One at a time. The interface hands back its id and `casesDone` so a
    client can show progress rather than guess.
    """
    cur.execute(
        f"SELECT {_SUBMISSION_COLUMNS} FROM engineering_submissions"
        " WHERE user_id=? AND problem_id=? AND track=? AND status='evaluating'",
        (user_id, problem_id, track),
    )
    row = cur.fetchone()
    return None if row is None else _submission_row(row)


def submissions_of(cur, *, user_id: int, problem_id: str,
                   track: str) -> list[dict]:
    """One player's whole history on a track, newest first. No pagination."""
    cur.execute(
        f"SELECT {_SUBMISSION_COLUMNS} FROM engineering_submissions"
        " WHERE user_id=? AND problem_id=? AND track=? ORDER BY id DESC",
        (user_id, problem_id, track),
    )
    return [_submission_row(row) for row in cur.fetchall()]


def last_non_ce_per_player(cur, *, problem_id: str, track: str,
                           submitted_at_or_before: str | None = None
                           ) -> list[dict]:
    """Each player's newest non-CE submission (X16).

    The one membership rule, used by both the ladder and the system test: a
    player whose every submission is CE has no row here and appears on neither
    board. `MAX(id)` rather than `MAX(submitted_at)` -- ids are unique.

    `submitted_at_or_before` bounds the *set of candidates* before the
    per-player maximum is taken. That is what the system test wants: "the last
    submission made before `endsAt`", not "the last submission, if it happens
    to predate `endsAt`" -- a player who submits after the end still competes
    on the live board, but the final board is the program they had when time
    ran out (X19).
    """
    where = ["problem_id=?", "track=?",
             "status NOT IN ('compile_failed','evaluation_failed')"]
    params: list = [problem_id, track]
    if submitted_at_or_before is not None:
        where.append("submitted_at<=?")
        params.append(submitted_at_or_before)
    cur.execute(
        f"SELECT {_SUBMISSION_COLUMNS} FROM engineering_submissions"
        f" WHERE id IN ("
        f"   SELECT MAX(id) FROM engineering_submissions"
        f"    WHERE {' AND '.join(where)}"
        f"    GROUP BY user_id)"
        f" ORDER BY id",
        params,
    )
    return [_submission_row(row) for row in cur.fetchall()]


def is_latest_non_ce(cur, submission_id: int, *, ends_at: str) -> bool:
    """Whether this is its player's last valid submission at `endsAt`.

    Used when a contest run that was still evaluating at `endsAt` finishes:
    only the last valid submission made by `endsAt` is re-run, and a later
    submission must not stop that batch from being created.
    """
    cur.execute(
        "SELECT user_id, problem_id, track FROM engineering_submissions"
        " WHERE id=?",
        (submission_id,),
    )
    row = cur.fetchone()
    if row is None:
        return False
    user_id, problem_id, track = row
    cur.execute(
        "SELECT MAX(id) FROM engineering_submissions"
        " WHERE user_id=? AND problem_id=? AND track=?"
        "   AND submitted_at<=?"
        "   AND status NOT IN ('compile_failed','evaluation_failed')",
        (user_id, problem_id, track, ends_at),
    )
    return cur.fetchone()[0] == submission_id


def set_status(cur, submission_id: int, *, status: str) -> bool:
    """Move a submission out of `evaluating`. Returns whether it moved.

    The `WHERE status='evaluating'` guard is the whole of the state machine's
    safety: a second settle that races the first finds nothing to update and
    is a no-op, not a double transition.

    No `now`: the table carries no `updated_at` on purpose (spec §一). Every
    write already runs under a state guard, and a timestamp would only serve
    debugging -- where the log has one already.
    """
    cur.execute(
        "UPDATE engineering_submissions SET status=?"
        " WHERE id=? AND status='evaluating'",
        (status, submission_id),
    )
    return cur.rowcount == 1


def add_case_totals(
    cur, submission_id: int, *, phase: str, score: int, failed: bool
) -> None:
    """Add one finished case to the running counters.

    `score` on the row is the sum of finished cases, refreshed on every settle
    rather than left to the end: `mysubmission` shows a partial sum while
    `evaluating` (contract §二), and a sum computed from the row's own
    counters is one fewer query than re-summing the detail table every read.

    `st_status` moves `pending -> running` on the first case that arrives. It
    does not move to `done` here: only `advance` knows that every case has
    answered.
    """
    if phase == PHASE_CONTEST:
        cur.execute(
            "UPDATE engineering_submissions SET"
            " cases_done = cases_done + 1,"
            " cases_failed = cases_failed + ?,"
            " score = score + ?"
            " WHERE id=?",
            (1 if failed else 0, score, submission_id),
        )
    else:
        cur.execute(
            "UPDATE engineering_submissions SET"
            " st_cases_done = COALESCE(st_cases_done, 0) + 1,"
            " st_cases_failed = COALESCE(st_cases_failed, 0) + ?,"
            " st_score = COALESCE(st_score, 0) + ?,"
            " st_status = CASE WHEN st_status='pending' THEN 'running'"
            "                  ELSE st_status END"
            " WHERE id=?",
            (1 if failed else 0, score, submission_id),
        )


def mark_pending_system(cur, submission_id: int) -> None:
    """Put one submission into the system-test queue.

    Only called for a submission that was still `evaluating` when `endsAt`
    passed and whose contest run has now finished (`advance.on_result` does
    the ordering). The `st_status IS NULL` guard is what stops a second
    settle from re-queueing a batch that is already running.
    """
    cur.execute(
        "UPDATE engineering_submissions SET st_status='pending',"
        " st_cases_done=0, st_cases_failed=0, st_score=0"
        " WHERE id=? AND st_status IS NULL AND status='done'",
        (submission_id,),
    )


def finish_system_test(cur, submission_id: int) -> None:
    cur.execute(
        "UPDATE engineering_submissions SET st_status='done' WHERE id=?",
        (submission_id,),
    )


def set_compile_error(cur, submission_id: int, text: str) -> None:
    cur.execute(
        "UPDATE engineering_submissions SET compile_error=? WHERE id=?",
        (text, submission_id),
    )


def user_of(cur, submission_id: int) -> int:
    cur.execute(
        "SELECT user_id FROM engineering_submissions WHERE id=?",
        (submission_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise KeyError(f"no engineering submission {submission_id}")
    return row[0]


def code_of(cur, submission_id: int) -> str:
    """The source of one submission, read only by the author's detail view.

    Its own read rather than a column on `_SUBMISSION_COLUMNS`: a submission
    can carry 256 KiB of source, and the history list, the ladder and the PUT
    echo have no business copying it. A missing row raises, like `user_of`;
    the API resolves the row before asking, so this only fires on a bad id.
    """
    cur.execute(
        "SELECT code FROM engineering_submissions WHERE id=?",
        (submission_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise KeyError(f"no engineering submission {submission_id}")
    return row[0]


# ── case results ────────────────────────────────────────────────────────────


def record_case(
    cur, submission_id: int, *, phase: str, case_index: int,
    verdict: str, score: int,
) -> bool:
    """Store one case's result. Returns False for a duplicate.

    **The primary key does the de-duplication.** A case can be dispatched,
    reclaimed and dispatched again; whichever result arrives first wins, and
    the second is a duplicate `INSERT` that the key refuses. That is deliberate:
    the seed is fixed (X27), so both runs are of the same input and the first
    answer is as good as the second -- counting twice would double the score.
    """
    cur.execute(
        "INSERT INTO engineering_case_results"
        " (submission_id, phase, case_index, verdict, score)"
        " VALUES (?,?,?,?,?)"
        " ON CONFLICT(submission_id, phase, case_index) DO NOTHING",
        (submission_id, phase, case_index, verdict, score),
    )
    return cur.rowcount == 1


def case_results(cur, submission_id: int, *, phase: str) -> list[dict]:
    """Every stored case for one submission and phase, by index.

    The interface does not promise order to a client, but returning it sorted
    costs nothing and makes the tests and the human reader agree.
    """
    cur.execute(
        "SELECT case_index, verdict, score FROM engineering_case_results"
        " WHERE submission_id=? AND phase=? ORDER BY case_index",
        (submission_id, phase),
    )
    return [
        {"index": index, "verdict": verdict, "score": score}
        for index, verdict, score in cur.fetchall()
    ]


def total_score(cur, submission_id: int, *, phase: str) -> int:
    """SUM of a submission's case scores in one phase.

    Recomputed rather than trusted from the row: the row's `score` is the
    running sum that a reader sees, but the board must agree with the detail,
    and summing 150 rows is not worth a second source of truth that can drift.
    """
    cur.execute(
        "SELECT COALESCE(SUM(score), 0) FROM engineering_case_results"
        " WHERE submission_id=? AND phase=?",
        (submission_id, phase),
    )
    return cur.fetchone()[0]


# ── tags ────────────────────────────────────────────────────────────────────


def credit_tags(cur, submission_id: int, *, phase: str,
                tags: list[str]) -> None:
    """Add one to each word this case earned, keyed by submission and phase.

    **One case, one credit per word it carried.** The count is per case, not
    per submission: three cases that each said `correct` make `correct: 3`.
    A word repeated inside one case's list counts twice -- the list is what the
    judge said, and this layer does not reinterpret it. `settle` is what decides
    a case is worth counting at all (first write only).
    """
    for tag in tags:
        cur.execute(
            "INSERT INTO engineering_submission_stats"
            " (submission_id, phase, tag, count) VALUES (?,?,?,1)"
            " ON CONFLICT(submission_id, phase, tag)"
            " DO UPDATE SET count = count + 1",
            (submission_id, phase, tag),
        )


def read_tags(cur, submission_id: int, *, phase: str | None = None,
              vocabulary: tuple[str, ...] = ()) -> dict:
    """`{word: count}` for one submission, in one phase or summed over both.

    `phase=None` is the summed answer. `settle` writes per phase and the
    interface shows both blocks, so nothing in the server asks for the sum
    today; the parameter exists because "this program's words" is a question
    with a meaning of its own, and a caller that wants it should not have to
    add two dicts and re-apply the zero fill.

    `vocabulary` is the pack's `statsTags`: every declared word is present,
    zero included, so a client renders a fixed set of rows without first asking
    which words exist. A word the counts know but the declaration does not is
    still reported -- a judge emitting an undeclared word should be visible,
    not hidden.
    """
    if phase is None:
        cur.execute(
            "SELECT tag, SUM(count) FROM engineering_submission_stats"
            " WHERE submission_id=? GROUP BY tag",
            (submission_id,),
        )
    else:
        cur.execute(
            "SELECT tag, count FROM engineering_submission_stats"
            " WHERE submission_id=? AND phase=?",
            (submission_id, phase),
        )
    counted = dict(cur.fetchall())
    return {tag: counted.get(tag, 0) for tag in vocabulary} | counted


def case_index_of_record(cur, record_id: int) -> tuple[int, int, str] | None:
    """`(submission_id, case_index, phase)` for a record, or None.

    The one indexed read that turns a `record.finished` event into "which
    submission and which case". An engineering record with no job row is not
    this type's (another type shares `records`), and the caller treats that as
    "nothing to do" rather than an error.
    """
    cur.execute(
        "SELECT submission_id, case_index, phase FROM engineering_jobs"
        " WHERE record_id=?",
        (record_id,),
    )
    row = cur.fetchone()
    return None if row is None else (row[0], row[1], row[2])


# ── jobs ────────────────────────────────────────────────────────────────────


def add_job(cur, *, submission_id: int, record_id: int, case_index: int,
            phase: str) -> None:
    cur.execute(
        "INSERT INTO engineering_jobs"
        " (submission_id, record_id, case_index, phase) VALUES (?,?,?,?)",
        (submission_id, record_id, case_index, phase),
    )


def inflight(cur, submission_id: int, *, phase: str) -> int:
    """How many of this submission's records are created or dispatched (X26).

    Counted through `engineering_jobs`, not by matching the JSON in
    `records.files`. The spec's first sketch string-matched the submission id
    in that column; a join on a real key is the same cost and cannot be fooled
    by a filename that happens to contain the digits.
    """
    cur.execute(
        "SELECT COUNT(*) FROM engineering_jobs j"
        "  JOIN records r ON r.id = j.record_id"
        " WHERE j.submission_id=? AND j.phase=?"
        "   AND r.state IN ('created','dispatched')",
        (submission_id, phase),
    )
    return cur.fetchone()[0]


def job_count(cur, submission_id: int, *, phase: str) -> int:
    """How many cases of this batch have a record.

    Creation is **dense and ascending** -- `judge.create_records` walks the
    seed list in order and creates every index it reaches -- so this count is
    also the index of the next case to create. That makes top-up O(1) instead
    of re-reading the whole index set once per settle (3000 cases x 3000
    settles is 9M rows otherwise).

    The one deletion path (a compile failure removing still-`created`
    siblings) only runs when the submission is already CE, after which nothing
    tops up again, so it cannot punch a hole this count would trip on.
    """
    cur.execute(
        "SELECT COUNT(*) FROM engineering_jobs"
        " WHERE submission_id=? AND phase=?",
        (submission_id, phase),
    )
    return cur.fetchone()[0]


def has_evaluation_failed(cur, submission_id: int, *, phase: str) -> bool:
    cur.execute(
        "SELECT 1 FROM engineering_case_results"
        " WHERE submission_id=? AND phase=? AND verdict='evaluation_failed'",
        (submission_id, phase),
    )
    return cur.fetchone() is not None


def case_result_count(cur, submission_id: int, *, phase: str,
                      verdicts: tuple[str, ...]) -> int:
    marks = ",".join("?" * len(verdicts))
    cur.execute(
        f"SELECT COUNT(*) FROM engineering_case_results"
        f" WHERE submission_id=? AND phase=? AND verdict IN ({marks})",
        (submission_id, phase, *verdicts),
    )
    return cur.fetchone()[0]


def has_case_result(cur, submission_id: int, *, phase: str,
                    case_index: int) -> bool:
    """Whether this case has a stored result yet.

    `advance.on_result` asks this before writing the "no outcome arrived"
    failure (X27): a judge crash never reaches `settle`, so the 0 has to be
    recorded from the advancer, and asking first is what stops it from
    overwriting a real result on the path where `settle` did run.
    """
    cur.execute(
        "SELECT 1 FROM engineering_case_results"
        " WHERE submission_id=? AND phase=? AND case_index=?",
        (submission_id, phase, case_index),
    )
    return cur.fetchone() is not None


def uncreated_record_ids(cur, submission_id: int, *, phase: str) -> list[int]:
    """Record ids for this submission still in `created`. Used by CE cleanup.

    **Only `created`.** A `dispatched` record may be running right now; deleting
    it would orphan a sandbox's answer that is already on its way back.
    """
    cur.execute(
        "SELECT j.record_id FROM engineering_jobs j"
        "  JOIN records r ON r.id = j.record_id"
        " WHERE j.submission_id=? AND j.phase=? AND r.state='created'",
        (submission_id, phase),
    )
    return [row[0] for row in cur.fetchall()]


def delete_records(cur, record_ids: list[int]) -> None:
    """Delete records and their job rows.

    `engineering_jobs.record_id` references `records(id)` with no cascade, so
    the job rows go first. The caller passes ids it already proved are
    `created`.
    """
    for record_id in record_ids:
        cur.execute("DELETE FROM engineering_jobs WHERE record_id=?", (record_id,))
        cur.execute("DELETE FROM records WHERE id=?", (record_id,))


# ── live ladder ──────────────────────────────────────────────────────────────


def live_ladder(cur, *, problem_id: str, track: str) -> list[dict]:
    """Each player's last non-CE submission, ranked by score (X16).

    `MAX(id)` rather than `MAX(submitted_at)`: ids are unique and timestamps
    are not, and "the last submission" has to have one definite answer.

    The CE filter is inside the subquery, which is what makes a player whose
    every submission is CE absent rather than zero: they did not submit
    anything that ran.

    **`done` rather than `<> 'compile_failed'`.** A submission that is still
    evaluating has a partial score, and contract §二 says a partial sum "只在这里
    出现，不进榜" -- the board shows what a player has *finished*, not how far
    along they are. The difference is visible: with `<>` a player would appear
    at rank 1 halfway through their first case and slide down as the rest
    arrived.

    Ties are ranked by the caller (`api._rank`) so the same rule is used for
    both boards.
    """
    cur.execute(
        """
        SELECT s.user_id, s.id, s.score, s.submitted_at, s.language,
               s.code_hash, s.cases_failed
          FROM engineering_submissions s
          JOIN (
                SELECT user_id, MAX(id) AS last_id
                  FROM engineering_submissions
                 WHERE problem_id=? AND track=? AND status='done'
                 GROUP BY user_id
               ) last ON last.last_id = s.id
         ORDER BY s.score DESC, s.user_id
        """,
        (problem_id, track),
    )
    return [
        {
            "user_id": user_id,
            "submission_id": submission_id,
            "score": score,
            "submitted_at": submitted_at,
            "language": language,
            "code_hash": digest,
            "cases_failed": cases_failed,
        }
        for (user_id, submission_id, score, submitted_at, language, digest,
             cases_failed) in cur.fetchall()
    ]


# ── final board ──────────────────────────────────────────────────────────────


def final_rows(cur, *, problem_id: str, track: str) -> list[dict]:
    """The frozen board, by rank. Empty until `freeze_final` has run."""
    cur.execute(
        """
        SELECT f.rank, f.score, f.user_id, f.submission_id, f.cases_failed,
               s.submitted_at, s.language, s.code_hash
          FROM engineering_final f
          JOIN engineering_submissions s ON s.id = f.submission_id
         WHERE f.problem_id=? AND f.track=?
         ORDER BY f.rank, f.user_id
        """,
        (problem_id, track),
    )
    return [
        {
            "rank": rank,
            "score": score,
            "user_id": user_id,
            "submission_id": submission_id,
            "cases_failed": cases_failed,
            "submitted_at": submitted_at,
            "language": language,
            "code_hash": digest,
        }
        for (rank, score, user_id, submission_id, cases_failed, submitted_at,
             language, digest) in cur.fetchall()
    ]


def freeze_final(cur, *, problem_id: str, track: str, now: str,
                 ends_at: str, system_case_count: int) -> int:
    """Copy the system-test scores into `engineering_final`, ranked. Returns rows.

    **Who is on it:** submissions whose system run finished (`st_status='done'`)
    and that are still their player's last non-CE submission. A player who
    submitted again after `endsAt` is not re-run (X19) and does not appear even
    if their old row has a system score; the interface's "the live board is
    what you played" rule and this one have to agree, so eligibility is decided
    here by the same `MAX(id)` query the live board uses.

    **Idempotent.** `ON CONFLICT DO NOTHING` means the retry after a crash
    between "freeze" and "mark ended" (`type._finish`) cannot double-write or
    re-rank a board that is already published.

    Ties share a rank, and the next rank skips (`1, 1, 3`), which is computed
    here so the stored number is the one the client renders.
    """
    rows = _final_candidates(
        cur, problem_id=problem_id, track=track, ends_at=ends_at,
        system_case_count=system_case_count)
    ranked = assign_ranks(rows)
    written = 0
    for row in ranked:
        cur.execute(
            "INSERT INTO engineering_final"
            " (problem_id, track, user_id, rank, score, submission_id,"
            "  cases_failed, frozen_at)"
            " VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT(problem_id, track, user_id) DO NOTHING",
            (problem_id, track, row["user_id"], row["rank"], row["score"],
             row["submission_id"], row["cases_failed"], now),
        )
        written += cur.rowcount
    return written


def _final_candidates(cur, *, problem_id: str, track: str,
                      ends_at: str, system_case_count: int) -> list[dict]:
    cur.execute(
        """
        SELECT s.user_id, s.id, s.st_score, s.st_cases_failed
          FROM engineering_submissions s
          JOIN (
                SELECT user_id, MAX(id) AS last_id
                  FROM engineering_submissions
                 WHERE problem_id=? AND track=?
                   AND submitted_at<=?
                   AND status NOT IN ('compile_failed','evaluation_failed')
                 GROUP BY user_id
               ) last ON last.last_id = s.id
         WHERE s.st_status='done' AND s.st_score IS NOT NULL
           AND NOT EXISTS (
                 SELECT 1 FROM engineering_case_results cr
                  WHERE cr.submission_id=s.id AND cr.phase='system'
                    AND cr.verdict='evaluation_failed')
           AND (SELECT COUNT(*) FROM engineering_case_results cr
                  WHERE cr.submission_id=s.id AND cr.phase='system'
                    AND cr.verdict IN ('ok','failed')) = ?
         ORDER BY s.st_score DESC, s.user_id
        """,
        (problem_id, track, ends_at, system_case_count),
    )
    return [
        {"user_id": user_id, "submission_id": submission_id,
         "score": score, "cases_failed": failed}
        for user_id, submission_id, score, failed in cur.fetchall()
    ]


def assign_ranks(rows: list[dict]) -> list[dict]:
    """Competition ranking: equal scores share a rank, the next skips.

    `1, 1, 3` -- the AHC rule the contract quotes (`同じ得点を複数の参加者が
    得た場合、提出時刻に関わらず同じ順位となる`). Written by hand rather than
    with SQL's RANK() because the frozen number is what the client shows, and
    computing it in one readable place is easier to verify than an analytic
    function in an INSERT ... SELECT.

    Shared by both boards: the live ladder ranks at read time, the final board
    at freeze time, and two implementations would eventually disagree.
    """
    rank = 0
    previous = object()          # sentinel: no score equals an `object()`
    for index, row in enumerate(rows, start=1):
        if row["score"] != previous:
            rank = index
            previous = row["score"]
        row["rank"] = rank
    return rows


# ── problem state ─────────────────────────────────────────────────────────────


def problem_state(cur, problem_id: str) -> dict | None:
    """Engineering's phase row for a problem, or None while the contest runs."""
    cur.execute(
        "SELECT phase, system_test_started_at, system_test_done_at"
        "  FROM engineering_problem_state WHERE problem_id=?",
        (problem_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return {
        "phase": row[0],
        "system_test_started_at": row[1],
        "system_test_done_at": row[2],
    }


def system_test_counts(cur, problem_id: str, track: str) -> dict:
    """How many submissions are pending, running and done on one track."""
    cur.execute(
        "SELECT"
        " COALESCE(SUM(CASE WHEN st_status='pending' THEN 1 ELSE 0 END), 0),"
        " COALESCE(SUM(CASE WHEN st_status='running' THEN 1 ELSE 0 END), 0),"
        " COALESCE(SUM(CASE WHEN st_status='done'    THEN 1 ELSE 0 END), 0),"
        " COUNT(*)"
        "  FROM engineering_submissions"
        " WHERE problem_id=? AND track=? AND st_status IS NOT NULL",
        (problem_id, track),
    )
    pending, running, done, total = cur.fetchone()
    return {"total": total, "pending": pending, "running": running,
            "done": done}
