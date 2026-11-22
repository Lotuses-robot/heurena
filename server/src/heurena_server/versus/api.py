"""The versus half of the user-facing API.

Submission, matchmaking, ladder, game history. Each function is thin: it reads
the session, calls one store function, and returns a dict. The only choices are
about which errors to raise, and those are in the table in
docs/server-接口契约.md.
"""

from __future__ import annotations

from heurena_server.core.errors import ApiError
from heurena_server.versus import store
from heurena_server.versus.rules import outcomes

GAMES_PER_MATCH = 10


# ── submissions ──────────────────────────────────────────────────────────────


def get_submission(cur, *, user_id: int, problem_id: str) -> dict:
    """My code, for editing. Requires login; this is the only place it is returned."""
    row = store.active_submission(cur, user_id=user_id, problem_id=problem_id)
    if row is None:
        raise ApiError(404, "no_submission", "你还没有提交过代码")
    return {
        "id": row["id"],
        "code": row["code"],
        "submittedAt": row["submitted_at"],
        "sizeBytes": len(row["code"].encode("utf-8")),
        "frozen": row["frozen"],
    }


def submission_summary(cur, *, user_id: int, problem_id: str) -> dict | None:
    """The same submission without the code.

    The problem page shows "you have submitted, at this time"; it does not need
    the source. Sending it would put every user's code in the page payload,
    which is both needless and a leak (接口契约 §二: "不在这返回的：… 提交代码全文").
    """
    row = store.active_submission(cur, user_id=user_id, problem_id=problem_id)
    if row is None:
        return None
    return {
        "id": row["id"],
        "submittedAt": row["submitted_at"],
        "sizeBytes": len(row["code"].encode("utf-8")),
        "frozen": row["frozen"],
    }


def put_submission(
    cur, *, user_id: int, problem_id: str, code: object, now: str, max_bytes: int
) -> dict:
    if not isinstance(code, str):
        raise ApiError(400, "bad_request", "code must be a string")
    if not code:
        raise ApiError(400, "code_empty", "代码不能为空")
    if len(code.encode("utf-8")) > max_bytes:
        raise ApiError(400, "code_too_large", f"代码超过 {max_bytes} 字节")

    _require_problem(cur, problem_id)
    _require_started(cur, problem_id)
    _require_not_in_match(cur, user_id)

    previous = store.active_submission(cur, user_id=user_id, problem_id=problem_id)
    submission_id = store.submit(
        cur, user_id=user_id, problem_id=problem_id, code=code, now=now
    )
    return {
        "id": submission_id,
        "submittedAt": now,
        "sizeBytes": len(code.encode("utf-8")),
        "frozen": False,
        "replacedId": previous["id"] if previous else None,
    }


# ── matchmaking ──────────────────────────────────────────────────────────────


def get_match(cur, *, user_id: int, problem_id: str) -> dict:
    row = _active_match(cur, user_id=user_id)
    return {"match": _match_dict(cur, row) if row else None}


def post_match(cur, *, user_id: int, problem_id: str, now: str) -> dict:
    _require_problem(cur, problem_id)

    submission = store.active_submission(
        cur, user_id=user_id, problem_id=problem_id
    )
    if submission is None:
        raise ApiError(409, "no_submission", "先提交代码才能开始匹配")
    if submission["frozen"]:
        raise ApiError(409, "submission_frozen", "代码被冻结，重新提交后才能匹配")

    _require_started(cur, problem_id)
    if _active_match(cur, user_id=user_id):
        raise ApiError(409, "match_already_active", "你已经有进行中的匹配")

    # No opponent check: a lone player may queue. The match stays queued, holds
    # no gate slot, and can be cancelled -- see docs/server-接口契约.md §三.
    cur.execute(
        "INSERT INTO matches (user_id, problem_id, status, queued_at, games_target)"
        " VALUES (?,?,'queued',?,?)",
        (user_id, problem_id, now, GAMES_PER_MATCH),
    )
    row = _active_match(cur, user_id=user_id)
    return {"match": _match_dict(cur, row)}


def delete_match(cur, *, user_id: int, problem_id: str, now: str) -> None:
    row = _active_match(cur, user_id=user_id)
    if row is None:
        raise ApiError(404, "no_active_match", "你没有进行中的匹配")
    if row["status"] != "queued":
        raise ApiError(409, "match_running", "对局已经开始，不能取消")

    cur.execute(
        "UPDATE matches SET status='cancelled', finished_at=?"
        " WHERE id=? AND status='queued'",
        (now, row["id"]),
    )
    if cur.rowcount != 1:
        raise ApiError(409, "match_running", "对局已经开始，不能取消")


# ── reads ────────────────────────────────────────────────────────────────────


def ladder(cur, *, problem_id: str, user_id: int | None) -> dict:
    """The ladder as the problem's phase says it is: snapshot once ended.

    `status` describes the *problem*, not the ladder. `ended` means a frozen
    snapshot exists, and the rows are that snapshot -- which can be empty if
    everyone was frozen when the end time passed (L46).
    """
    _require_problem(cur, problem_id)
    return _ladder_payload(
        cur,
        problem_id=problem_id,
        user_id=user_id,
        rows=store.ladder(cur, problem_id=problem_id),
    )


def live_ladder(cur, *, problem_id: str, user_id: int | None) -> dict:
    """The ladder recomputed from `ratings`, even after the problem ended.

    Same shape as `ladder`, same `status`. The rows come from the live table
    regardless of whether a snapshot exists, so after an end this is "what the
    standings would be if they were computed now" -- including players the
    snapshot excluded and excluding anyone frozen since (L46).
    """
    _require_problem(cur, problem_id)
    return _ladder_payload(
        cur,
        problem_id=problem_id,
        user_id=user_id,
        rows=store.live_ladder(cur, problem_id=problem_id),
    )


def _ladder_payload(cur, *, problem_id: str, user_id: int | None,
                    rows: list[dict]) -> dict:
    status = "ended" if is_ended(cur, problem_id) else _phase(cur, problem_id)
    me = None
    if user_id is not None:
        # No special case for a frozen or absent player: they are not on the
        # rows, so `me` stays null. The interface has `mySubmission.frozen` to
        # explain why.
        name = _username(cur, user_id)
        for row in rows:
            if row.get("username") == name:
                me = {"rank": row["rank"], "rating": row["rating"]}
                break
    return {"status": status, "items": rows, "me": me}


def games(
    cur, *, user_id: int, problem_id: str, page: int, limit: int
) -> dict:
    _require_problem(cur, problem_id)
    if page < 1:
        raise ApiError(400, "bad_request", "page starts at 1")
    if not 1 <= limit <= 100:
        raise ApiError(400, "bad_request", "limit must be between 1 and 100")
    return store.my_games(
        cur, user_id=user_id, problem_id=problem_id, page=page, limit=limit
    )


#: How many finished games the problem page carries. Ten is one match: a
#: player opening the page wants "how is my current run going?", not a history.
PROBLEM_PAGE_GAMES = 10


def recent_games(cur, *, user_id: int, problem_id: str) -> list[dict]:
    """The last few games, for the problem page.

    Same rows as `/games`, without pagination and without the total: the page
    shows a short strip, and a count nobody displays is a query nobody needs.

    No `_require_problem` here -- the page route has already fetched the
    problem by the time this runs, and a missing problem would have failed
    there.
    """
    return store.recent_games(
        cur, user_id=user_id, problem_id=problem_id, limit=PROBLEM_PAGE_GAMES
    )


# ── helpers ──────────────────────────────────────────────────────────────────


def _require_started(cur, problem_id: str) -> None:
    """`upcoming` problems can be read but not played (接口契约 §二)."""
    cur.execute("SELECT starts_at FROM problems WHERE id=?", (problem_id,))
    from heurena_server.core import clock

    if clock.now() < cur.fetchone()[0]:
        raise ApiError(409, "problem_not_started", "题目还没到开始时间")


def _require_problem(cur, problem_id: str) -> None:
    cur.execute("SELECT 1 FROM problems WHERE id=?", (problem_id,))
    if cur.fetchone() is None:
        raise ApiError(404, "problem_not_found", "题目不存在")


def _require_not_in_match(cur, user_id: int) -> None:
    row = _active_match(cur, user_id=user_id)
    if row is None:
        return
    code = "match_in_progress" if row["status"] == "running" else "match_queued"
    raise ApiError(409, code, "排队或对局中不能更换代码")


def _active_match(cur, *, user_id: int):
    cur.execute(
        "SELECT id, status, queued_at, started_at FROM matches"
        " WHERE user_id=? AND status IN ('queued','running')",
        (user_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return {"id": row[0], "status": row[1], "queued_at": row[2], "started_at": row[3]}


def _match_dict(cur, row) -> dict:
    cur.execute(
        "SELECT COUNT(*) FROM versus_records v JOIN records r ON r.id=v.record_id"
        " WHERE v.match_id=? AND r.state='finished'"
        "   AND " + outcomes.effective_game_sql("v.verdict"),
        (row["id"],),
    )
    return {
        "id": row["id"],
        "status": row["status"],
        "queuedAt": row["queued_at"],
        "startedAt": row["started_at"],
        "gamesCompleted": cur.fetchone()[0],
        "gamesTarget": GAMES_PER_MATCH,
    }


def is_ended(cur, problem_id: str) -> bool:
    """Whether a frozen ladder exists -- what "ended" means for a versus problem.

    Public because core asks this question through the composition point; core
    cannot see `rating_snapshots` (docs/server-模块划分.md §五).
    """
    cur.execute("SELECT 1 FROM rating_snapshots WHERE problem_id=? LIMIT 1", (problem_id,))
    return cur.fetchone() is not None



def _phase(cur, problem_id: str) -> str:
    from heurena_server.core import clock

    cur.execute("SELECT starts_at FROM problems WHERE id=?", (problem_id,))
    starts_at = cur.fetchone()[0]
    return "upcoming" if clock.now() < starts_at else "ongoing"


def _username(cur, user_id: int) -> str:
    cur.execute("SELECT username FROM users WHERE id=?", (user_id,))
    return cur.fetchone()[0]