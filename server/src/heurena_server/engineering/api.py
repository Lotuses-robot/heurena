"""The engineering user-facing API: the eight endpoints, as functions.

Thin, like `versus/api.py`: each function reads what it needs, calls `store`,
and returns a dict. The choices are which errors to raise and which fields a
viewer may see; both are in `docs/api.md`.

**No clock here.** `now` is passed in from the route, as everywhere else. The
interface's `status` for the ladder is the problem type's phase
(`type.track_phases`), requested through the same function the rest of the
platform uses, so the board and the problem page never disagree about whether
`endsAt` has passed.

Two visibility rules, and both come from X24:

* per-case detail is the author's only -- a case-by-case score is gradient
  information about which inputs a program handles;
* `compileError` is the author's only -- a compiler echoes source lines, which
  is the same leak by a different door.
"""

from __future__ import annotations

from heurena_server.core import clock
from heurena_server.core.errors import ApiError
from heurena_server.engineering import judge, store
from heurena_server.engineering import type as engineering_type
from heurena_server.versus.rules import languages


# ── tracks ────────────────────────────────────────────────────────────────--


def _require_problem(cur, problem_id: str) -> None:
    cur.execute("SELECT 1 FROM problems WHERE id=?", (problem_id,))
    if cur.fetchone() is None:
        raise ApiError(404, "problem_not_found", "题目不存在")


def _require_track(cur, problem_id: str, track: str) -> None:
    """404 unless the problem declares this track.

    Read from `problems.tracks`, which the loader wrote -- engineering has one
    formal track (X20), but the list is still the source rather than a
    hard-coded `main`, so a pack that names its track differently works.
    """
    cur.execute("SELECT tracks FROM problems WHERE id=?", (problem_id,))
    row = cur.fetchone()
    if row is None:
        raise ApiError(404, "problem_not_found", "题目不存在")
    ids = engineering_type._track_ids(row[0])
    if track not in ids:
        raise ApiError(404, "track_not_found", "这道题没有这条赛道")


def _require_started(cur, problem_id: str) -> None:
    cur.execute("SELECT starts_at FROM problems WHERE id=?", (problem_id,))
    if clock.now() < cur.fetchone()[0]:
        raise ApiError(409, "problem_not_started", "题目还没到开始时间")


def _pack(problem_id: str):
    """The pack, or a 500. The interface needs its seed count."""
    pack = engineering_type.pack_of(problem_id)
    if pack is None:
        raise ApiError(500, "internal_error", "题目文件不可读")
    return pack


def _problem_phase(cur, problem_id: str, track: str) -> str:
    """That **track's** phase, from the type (never `upcoming` -- core owns that).

    Takes `track` because the answer is per track. It used to take the first
    (only) entry of the dict, which was right while engineering had exactly one
    track and silently wrong the moment it had two: every track would report
    whichever phase happened to come out of the dict first.

    For engineering the phases cannot actually differ -- one `endsAt`, one
    system test, one `engineering_problem_state` row -- but reading the
    requested track's own answer means a future per-track wind-down would not
    need this function changed again.
    """
    phases = engineering_type.track_phases(
        cur, problem_id=problem_id, now=clock.now())
    return phases.get(track, "ongoing")


def _system_test_phase(cur, problem_id: str, pack) -> str:
    """`absent` / `scheduled` / `running` / `done` for the progress endpoint.

    Four words, contract §八. They are a different vocabulary from the track
    phase because they answer a different question:

        absent      no `systemTest` block, nothing will be re-run
        scheduled   `endsAt` passed, waiting for the last contest run to finish
        running     the re-run is in flight
        done        finished; `/ladder/final` is available
    """
    if pack.system_test is None:
        return "absent"
    state = store.problem_state(cur, problem_id)
    if state is None:
        return "scheduled"
    if state["phase"] == "ended":
        return "done"
    counts = store.system_test_counts(cur, problem_id)
    if counts["running"] or counts["pending"]:
        return "running"
    # `ending` with no system batch started and contest runs still in flight
    # is `scheduled`: the state row exists but the work has not begun.
    cur.execute(
        "SELECT COUNT(*) FROM engineering_submissions"
        " WHERE problem_id=? AND status='evaluating'", (problem_id,))
    if cur.fetchone()[0]:
        return "scheduled"
    return "running"


# ── submission payloads ──────────────────────────────────────────────────────


def _submission_payload(cur, *, row: dict, pack, user_id: int,
                        is_current: bool) -> dict:
    """One submission as the interface shows it. **No source, no cases.**

    `isCurrent` is passed in, not computed here: "is this the one on the
    board" is a question about the whole history (only one row per player has
    it), and answering it per row would need the whole list.
    """
    del user_id  # the caller already knows whose row this is
    return {
        "id": row["id"],
        "codeHash": row["code_hash"],
        "submittedAt": row["submitted_at"],
        "sizeBytes": row["size_bytes"],
        "language": row["language"],
        "status": row["status"],
        "score": row["score"],
        "casesTotal": len(pack.seeds),
        "casesDone": row["cases_done"],
        "casesFailed": row["cases_failed"],
        # `systemTest` is only meaningful on the current row: the others were
        # never re-run (X23 re-runs the last one). A NULL st_status on the
        # current row means "not eligible" (CE, or submitted after `endsAt`),
        # which the contract spells `null`.
        "systemTest": (row["st_status"] if is_current else None),
        "systemTestScore": (row["st_score"]
                            if is_current and row["st_status"] == "done"
                            else None),
        "isCurrent": is_current,
    }


def _current_id(cur, *, user_id: int, problem_id: str, track: str) -> int | None:
    current = store.current_submission(
        cur, user_id=user_id, problem_id=problem_id, track=track)
    return None if current is None else current["id"]


# ── 1. GET mysubmission ──────────────────────────────────────────────────────


def get_my_submission(cur, *, user_id: int, problem_id: str,
                      track: str) -> dict:
    """My current submission: the last non-CE one (X16).

    404 when there is none -- never submitted, or every attempt was CE. The
    contract's "current = my last successful submission" is exactly that: a
    compile failure is not a submission the board knows about.
    """
    _require_problem(cur, problem_id)
    _require_track(cur, problem_id, track)
    pack = _pack(problem_id)
    row = store.current_submission(
        cur, user_id=user_id, problem_id=problem_id, track=track)
    if row is None:
        raise ApiError(404, "no_submission", "你还没有提交过代码")
    return _submission_payload(cur, row=row, pack=pack, user_id=user_id,
                               is_current=True)


# ── 2. PUT mysubmission ──────────────────────────────────────────────────────


def submit(cur, *, user_id: int, problem_id: str, track: str, code: object,
           language: object, now: str, max_bytes: int,
           has_model: bool = False) -> dict:
    """Store a submission and start its evaluation.

    The two gates, both 409:

    * `evaluation_in_progress` (X21): one submission at a time. The answer
      carries the running submission's id and progress, so a client can show
      it instead of guessing.
    * `code_unchanged`: the hash matches the last submission **including a CE
      one**. Submitting the same broken code again should be refused, not
      recompiled.

    `endsAt` is not a gate (X19): a late submission is accepted and scores on
    the live board; it just does not reach the final board. `systemTest` on the
    response is `null` for the same reason.

    `has_model` is "the request carried a model file". Engineering has no
    channel for one (X10), so its presence is a 400 -- refused before anything
    is written.
    """
    if has_model:
        raise ApiError(400, "model_not_supported",
                       "工程题不接受 model 文件")
    if not isinstance(code, str):
        raise ApiError(400, "bad_request", "code must be a string")
    if not code:
        raise ApiError(400, "code_empty", "代码不能为空")
    if store.size_bytes(code) > max_bytes:
        raise ApiError(400, "code_too_large", f"代码超过 {max_bytes} 字节")
    language = languages.validate(language)

    _require_problem(cur, problem_id)
    _require_track(cur, problem_id, track)
    _require_started(cur, problem_id)

    running = store.evaluating_submission(
        cur, user_id=user_id, problem_id=problem_id, track=track)
    if running is not None:
        # **The contract wants the running submission's id and progress in the
        # 409 body** (§三 ①), so a client can show "12 of 150 done" without a
        # second request it is being blocked from making. `ApiError` carries
        # only code/message, so the two numbers ride on the exception as an
        # `extra` attribute the engineering route turns into response fields.
        # Keeping the shape in `ApiError` unchanged matters: every other
        # endpoint's error body is that one shape.
        error = ApiError(
            409, "evaluation_in_progress",
            "上一份提交还在评测中，完成后再提交")
        error.extra = {
            "submissionId": running["id"],
            "casesDone": running["cases_done"],
        }
        raise error

    latest = store.latest_submission(
        cur, user_id=user_id, problem_id=problem_id, track=track)
    digest = store.code_hash(code)
    if latest is not None and latest["code_hash"] == digest:
        raise ApiError(409, "code_unchanged", "和上一份提交的代码完全相同")

    pack = _pack(problem_id)
    submission_id = store.submit(
        cur, user_id=user_id, problem_id=problem_id, track=track,
        code=code, language=language, now=now)
    # **Only the new submission keeps its `data`** (X52). This runs after the
    # row exists, so the MAX(id) subquery sees it and spares it; every older
    # submission of this player on this track loses its data. The rows, the
    # scores and `engineering_case_results` are untouched (X9). Accepted
    # consequence: while this submission is still evaluating -- and even if it
    # turns out to be a compile failure -- the previous program's data is
    # already gone.
    store.prune_superseded_case_data(
        cur, user_id=user_id, problem_id=problem_id, track=track)
    row = store.submission(cur, submission_id)
    # The probe: one record, seed 0 (X25). The rest are created by
    # `advance.on_result` once the probe answers.
    judge.start_contest(cur, submission=row, pack=pack, now=now)
    return _submission_payload(
        cur, row=store.submission(cur, submission_id), pack=pack,
        user_id=user_id, is_current=True)


# ── 3. GET submissions ───────────────────────────────────────────────────────


def list_submissions(cur, *, user_id: int, problem_id: str, track: str) -> dict:
    """My whole history on this track, newest first. No pagination.

    `isCurrent` is true for exactly one row: the last non-CE submission. A
    player whose latest attempt is CE still has an earlier row as current --
    the board kept their last program.
    """
    _require_problem(cur, problem_id)
    _require_track(cur, problem_id, track)
    pack = _pack(problem_id)
    current_id = _current_id(
        cur, user_id=user_id, problem_id=problem_id, track=track)
    rows = store.submissions_of(
        cur, user_id=user_id, problem_id=problem_id, track=track)
    return {
        "items": [
            _submission_payload(cur, row=row, pack=pack, user_id=user_id,
                                is_current=(row["id"] == current_id))
            for row in rows
        ]
    }


# ── 4. GET submission/{sid} ──────────────────────────────────────────────────


def get_submission(cur, *, viewer_id: int | None, problem_id: str, track: str,
                   sid: int) -> dict:
    """One submission. Per-case detail and the compiler error: author only.

    X24: `cases` is the author's. The public fields -- id, username, hash,
    score, counts -- are what the ladder already publishes.
    """
    _require_problem(cur, problem_id)
    _require_track(cur, problem_id, track)
    pack = _pack(problem_id)
    row = store.submission(cur, sid)
    if row is None or row["problem_id"] != problem_id or row["track"] != track:
        raise ApiError(404, "submission_not_found", "提交不存在")

    owner = row["user_id"]
    current_id = _current_id(
        cur, user_id=owner, problem_id=problem_id, track=track)
    payload = _submission_payload(
        cur, row=row, pack=pack, user_id=owner,
        is_current=(row["id"] == current_id))
    payload["username"] = _username(cur, owner)

    is_author = viewer_id is not None and viewer_id == owner
    if is_author:
        payload["compileError"] = (
            row["compile_error"] if row["status"] == "compile_failed" else None)
        payload["cases"] = store.case_results(
            cur, sid, phase=store.PHASE_CONTEST)
    else:
        # The field exists for every viewer, null for everyone but the author:
        # a client renders one shape. A CE submission's error is null here
        # rather than hidden, so "why is my score 0" is answerable only by the
        # person who can act on it.
        payload["compileError"] = None
    return payload


def get_case_data(cur, *, viewer_id: int | None, problem_id: str, track: str,
                  sid: int, case_index: int, phase: str) -> dict:
    """One case's judge `data`, for the renderer. Author only, like `cases`.

    A separate endpoint rather than a key inside `cases` (X52): `data` can be
    hundreds of KB per case, and the detail endpoint already returns the whole
    `cases` array. Fetching it per case keeps one big replay off a page that
    shows a table.

    **The same visibility as `cases`** (X24): a viewer who is not the author is
    refused with `submission_not_found`, not a 403, so the endpoint does not
    confirm that a submission exists to someone who cannot read its detail.
    Anonymous callers never reach here -- the route requires a login first.

    `no_data` is a 404 and covers three cases deliberately: the judge sent no
    `data`, the case failed (no outcome), or a newer submission pruned this
    row. The client shows the same empty state for all three: "no replay for
    this case".
    """
    _require_problem(cur, problem_id)
    _require_track(cur, problem_id, track)
    row = store.submission(cur, sid)
    if row is None or row["problem_id"] != problem_id or row["track"] != track:
        raise ApiError(404, "submission_not_found", "提交不存在")
    if viewer_id is None or viewer_id != row["user_id"]:
        raise ApiError(404, "submission_not_found", "提交不存在")

    data = store.case_data(
        cur, sid, phase=phase, case_index=case_index)
    if data is None:
        raise ApiError(
            404, "no_data",
            "这一例没有可展示的数据：judge 未返回 data，或这一例失败，"
            "或它属于已被新提交取代的旧提交")
    return {"data": data}


# ── 5. GET ladder ────────────────────────────────────────────────────────────


def ladder(cur, *, user_id: int | None, problem_id: str, track: str) -> dict:
    """The live board: each player's last non-CE submission, ranked (X16).

    `status` is the track's phase -- `upcoming` / `ongoing` / `ending` /
    `ended`. `ended` here means the board is final, but the rows are still the
    *contest* scores, not the system-test scores; the latter has its own
    endpoint (contract §六/§七).
    """
    _require_problem(cur, problem_id)
    _require_track(cur, problem_id, track)
    rows = store.live_ladder(cur, problem_id=problem_id, track=track)
    store.assign_ranks(rows)
    return {
        "status": _problem_phase(cur, problem_id, track),
        "items": _ladder_items(cur, rows),
        "me": _me(cur, rows, user_id),
    }


# ── 6. GET ladder/final ──────────────────────────────────────────────────────


def final_ladder(cur, *, user_id: int | None, problem_id: str,
                 track: str) -> dict:
    """The final board. `absent` / `pending` / `done` (contract §七).

    `absent` when the pack has no `systemTest` -- then the live board *is* the
    final board (X23), and the frontend is told to show it rather than this
    one.
    """
    _require_problem(cur, problem_id)
    _require_track(cur, problem_id, track)
    pack = _pack(problem_id)
    if pack.system_test is None:
        return {"status": "absent"}

    state = store.problem_state(cur, problem_id)
    if state is None or state["phase"] != "ended":
        return {"status": "pending", "items": []}

    rows = store.final_rows(cur, problem_id=problem_id, track=track)
    return {
        "status": "done",
        "items": _ladder_items(cur, rows, frozen=True),
        "me": _me(cur, rows, user_id),
    }


# ── 7. GET systemtest ────────────────────────────────────────────────────────


def system_test_status(cur, *, problem_id: str, track: str) -> dict:
    """Progress of the system test: the four states of contract §八.

    `cases` is `systemTest.seeds.length` -- returned so the frontend does not
    read the pack itself. `deadlineAt` is X46's forced-finish moment, `null`
    before the test starts.
    """
    _require_problem(cur, problem_id)
    _require_track(cur, problem_id, track)
    pack = _pack(problem_id)
    phase = _system_test_phase(cur, problem_id, pack)
    if phase == "absent":
        return {"status": "absent"}

    state = store.problem_state(cur, problem_id)
    counts = store.system_test_counts(cur, problem_id)
    return {
        "status": phase,
        "cases": len(pack.system_test[0]) if pack.system_test else 0,
        "submissions": {
            "total": counts["total"],
            "done": counts["done"],
            "running": counts["running"] + counts["pending"],
        },
        "startedAt": state["system_test_started_at"] if state else None,
        "deadlineAt": state["system_test_deadline_at"] if state else None,
        "finishedAt": state["system_test_done_at"] if state else None,
    }


# ── shared ladder row shapes ─────────────────────────────────────────────────


def _ladder_items(cur, rows: list[dict], *, frozen: bool = False) -> list[dict]:
    """Ladder rows, identical for both boards (the contract wants one shape).

    `casesFailed` is the contest count on the live board and the system-test
    count on the final board -- they are different quantities that the contract
    chooses to name the same, because each board's `casesFailed` means "of the
    cases *this board* is scored on".
    """
    names = _usernames(cur, [row["user_id"] for row in rows])
    return [
        {
            "rank": row["rank"],
            "username": names.get(row["user_id"], ""),
            "score": row["score"],
            "submissionId": row["submission_id"],
            "submittedAt": row["submitted_at"],
            "language": row["language"],
            "codeHash": row["code_hash"],
            "casesFailed": row["cases_failed"],
        }
        for row in rows
    ]


def _me(cur, rows: list[dict], user_id: int | None) -> dict | None:
    if user_id is None:
        return None
    for row in rows:
        if row["user_id"] == user_id:
            return {"rank": row["rank"], "score": row["score"]}
    return None


def _usernames(cur, user_ids: list[int]) -> dict[int, str]:
    """Names for a page of rows, one query. `{}` for an empty list."""
    if not user_ids:
        return {}
    marks = ",".join("?" * len(user_ids))
    cur.execute(
        f"SELECT id, username FROM users WHERE id IN ({marks})",
        user_ids,
    )
    return dict(cur.fetchall())


def _username(cur, user_id: int) -> str:
    cur.execute("SELECT username FROM users WHERE id=?", (user_id,))
    return cur.fetchone()[0]
