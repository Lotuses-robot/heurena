"""The versus half of the user-facing API.

Submission, matchmaking, ladder, game history. Each function is thin: it reads
the session, calls one store function, and returns a dict. The only choices are
about which errors to raise, and those are in the table in
docs/server-接口契约.md.

Everything is scoped to a **track** (L48). A track is one contest on a problem:
the AI track and the human track are separate pools, separate ratings and
separate ladders that happen to share a statement and a judge.
"""

from __future__ import annotations

import json

from heurena_server.core import api as core_api
from heurena_server.core.errors import ApiError
from heurena_server.versus import store
from heurena_server.versus import type as versus_type
from heurena_server.versus.rules import languages, outcomes

GAMES_PER_MATCH = 10

#: What a problem with no `tracks` in its pack gets (migrations/002_tracks.sql
#: uses the same value, so an upgraded database and a fresh one agree).
DEFAULT_TRACK = {"id": "main", "name": "默认"}


# ── tracks ───────────────────────────────────────────────────────────────────


def tracks_of(cur, problem_id: str) -> list[dict]:
    """The tracks a problem declares -- id, name, rule. No status.

    Read from `problems.tracks`, which the loader wrote from the pack and
    refuses to change (L48) -- the same "written once" rule as `ends_at`,
    because deleting a track that has matches would orphan them.

    A track has no phase of its own. The problem has a start time and an end
    time; the one track-level fact is "has this track's ladder been frozen",
    and that belongs to the ladder, which is where it is computed and served.
    """
    cur.execute("SELECT tracks FROM problems WHERE id=?", (problem_id,))
    row = cur.fetchone()
    if row is None:
        raise ApiError(404, "problem_not_found", "题目不存在")
    return _parse_tracks(row[0])


def _parse_tracks(raw: str) -> list[dict]:
    """A stored `tracks` value, tolerated as far as a hand edit can break it.

    L31 permits editing the database directly. A malformed value should give a
    problem that lists its default track rather than a 500 on the problem
    page, so anything unparseable falls back to the default track.
    """
    try:
        value = json.loads(raw)
        tracks = [
            {"id": item["id"],
             "name": item.get("name", item["id"]),
             **({"rule": item["rule"]} if "rule" in item else {})}
            for item in value
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ]
    except (TypeError, ValueError, KeyError):
        return [dict(DEFAULT_TRACK)]
    return tracks or [dict(DEFAULT_TRACK)]


def require_track(cur, problem_id: str, track: str) -> None:
    """404 unless the problem declares this track."""
    if not any(t["id"] == track for t in tracks_of(cur, problem_id)):
        raise ApiError(404, "track_not_found", "这道题没有这条赛道")


def track_status(cur, problem_id: str, track: str) -> str:
    """`upcoming` / `ongoing` / `ending` / `ended` for one track.

    The only place this is exposed is the ladder payload's `status` -- there is
    no copy on the `tracks` list in the problem's own payload, because the
    question "is this track still live" has exactly one answer and one home.

    **This asks versus's own type object, not `core.events`.** Both end up in
    the same place -- `versus.type.track_phases` -- but going through the
    registry would make the data layer depend on which types happen to be
    registered at the moment, and every unit test of the ladder would have to
    build a whole app first. The registry is core's seam; inside versus, the
    call is direct.
    """
    from heurena_server.core import clock

    phases = versus_type.track_phases(
        cur, problem_id=problem_id, now=clock.now())
    return phases.get(track, "ongoing")


# ── submissions ──────────────────────────────────────────────────────────────


def get_submission(cur, *, user_id: int, problem_id: str, track: str) -> dict:
    """My fighting code's metadata on this track.

    **No source.** The response identifies the program -- id, digest, size,
    when it was submitted, whether it is frozen -- and nothing else. A
    client that wants to edit has to keep its own copy: the server will not
    hand the code back (L64).

    `codeHash` is what makes the id useful: two submissions with the same
    hash are the same program, so a client can tell "unchanged" from
    "different" without seeing either.

    **The model fields are here because "reuse the last one" needs them.**
    Uploading again without a file reuses the previous model and charges
    nothing (`设计-model.bin数据结构与流程.md` §2.3), so a client that has just
    loaded the page cannot otherwise tell whether a model is attached, how big
    it is, or how close the player is to the 512 MiB quota. Quota is never
    refunded, so not showing it is not a cosmetic gap -- it is how someone
    overruns it by accident.

    `modelHash` survives collection: the row keeps its hash and size after the
    content is dropped, so "it was this file" stays answerable.

    **`modelBytes` here is the model's size, not what this submit paid.** The
    two differ exactly when a submit carries no file and reuses the previous
    model: nothing is charged, but the model is still there and still that big.
    Returning the charge made the page show "current model 0.0 MiB" for a
    0.47 MiB model. The charge is still in the database (`submissions.model_bytes`)
    because the quota sums it; it is simply not the answer to this question.
    """
    row = store.active_submission(
        cur, user_id=user_id, problem_id=problem_id, track=track
    )
    if row is None:
        raise ApiError(404, "no_submission", "你还没有提交过代码")
    return {
        "id": row["id"],
        "codeHash": row["code_hash"],
        "submittedAt": row["submitted_at"],
        "sizeBytes": row["size_bytes"],
        "language": row["language"],
        "frozen": row["frozen"],
        "modelBytes": row["model_size"] or 0,
        "modelHash": store.model_hash_of(cur, row["model_id"]),
        "quotaUsedBytes": store.upload_quota_used(
            cur, user_id=user_id, problem_id=problem_id, track=track),
        "quotaTotalBytes": store.UPLOAD_QUOTA_BYTES,
    }


def put_submission(
    cur, *, user_id: int, problem_id: str, track: str, code: object,
    now: str, max_bytes: int, language: object = None,
    model: bytes | None = None,
    collected: list | None = None,
) -> dict:
    """Store a submission: the code, and optionally a `model.bin`.

    `model` is the uploaded bytes, already read by the route (multipart is an
    HTTP concern and this layer does not parse requests). Three cases:

        None            no model this time -- **reuse the previous one**, and
                        charge no quota (`设计-model.bin数据结构与流程.md` §2.3)
        b""             the same as None: an empty file is not a model, and
                        writing a 0-byte `model.bin` would make the player's
                        `os.path.exists()` lie
        bytes           a new model, charged in full

    **Quota is charged per upload and never refunded.** Uploading the same
    content twice costs twice, which is the user's rule; `models` deduplicates
    the bytes on disk but the charge is recorded per submission.
    """
    if not isinstance(code, str):
        raise ApiError(400, "bad_request", "code must be a string")
    if not code:
        raise ApiError(400, "code_empty", "代码不能为空")
    if store.size_bytes(code) > max_bytes:
        raise ApiError(400, "code_too_large", f"代码超过 {max_bytes} 字节")
    # Before anything is written: a language the sandbox cannot run would
    # produce a submission that fails every game it is drawn into, and the
    # failure would surface as a judge crash rather than a rejected form.
    language = languages.validate(language)

    if model is not None and len(model) > store.MODEL_MAX_BYTES:
        # The route's Content-Length pre-check catches an oversized body
        # before it is read; this is the belt to that braces, for a caller
        # that assembled the bytes some other way.
        raise ApiError(
            413, "model_too_large",
            f"model.bin 超过 {store.MODEL_MAX_BYTES // (1024 * 1024)} MiB")

    _require_problem(cur, problem_id)
    require_track(cur, problem_id, track)
    _require_started(cur, problem_id)
    _require_not_in_match(cur, user_id, track)

    # An empty upload is "no model", not "an empty model" -- see the docstring.
    if model is not None and not model:
        model = None

    if model is not None:
        used = store.upload_quota_used(
            cur, user_id=user_id, problem_id=problem_id, track=track)
        if used + len(model) > store.UPLOAD_QUOTA_BYTES:
            raise ApiError(
                409, "upload_budget_exhausted",
                f"这个赛道的上传额度用完了（每人每赛道 "
                f"{store.UPLOAD_QUOTA_BYTES // (1024 * 1024)} MiB，"
                f"已用 {used // (1024 * 1024)} MiB）")

    previous = store.active_submission(
        cur, user_id=user_id, problem_id=problem_id, track=track
    )
    submission_id = store.submit(
        cur, user_id=user_id, problem_id=problem_id, track=track, code=code,
        language=language, now=now, model=model,
    )
    # **The bytes are written by the caller**, not here. `versus` does not
    # know where model blobs live -- that directory is a deployment setting
    # `dispatch` owns, and `versus` may not import `dispatch.api`
    # (docs/server-模块划分.md §五). The hash comes back so the composition
    # point can write the file and delete any blob collected below.
    model_hash = None
    if model is not None:
        model_hash = store.model_of(cur, submission_id)["hash"]
    # After the new row is in and the old one is deactivated: anything with no
    # active submission and no in-flight record can lose its bytes. Same
    # transaction, so a crash cannot leave the quota charged and the content
    # collected (or the reverse).
    #
    # **The file deletion waits until the transaction commits.** Doing it here
    # would unlink a blob the rollback then restores to `models` -- the row
    # would say the model is present while the file the driver reads is gone.
    # The caller passes a list it drains after `commit`.
    freed = store.collect_models(cur)
    if collected is not None:
        collected.extend(freed)
    elif freed:
        _collect_after_commit(freed)

    return {
        "id": submission_id,
        # The digest of what was just stored, so a client can confirm the
        # server holds the program it sent without fetching it back -- and
        # so this response has the same identity fields a GET would give.
        "codeHash": store.code_hash(code),
        "submittedAt": now,
        "sizeBytes": store.size_bytes(code),
        "language": language,
        "track": track,
        "frozen": False,
        "replacedId": previous["id"] if previous else None,
        # What was charged and what is left. The interface needs both to tell
        # "uploaded" from "reused" -- a reused model costs nothing, so a client
        # showing only the total cannot explain why it did not move.
        "modelBytes": len(model) if model is not None else 0,
        # The hash of what was just uploaded, or None. The caller writes the
        # blob under this name; without it the caller would have to search the
        # `models` table for the row it just created.
        "modelHash": model_hash,
        "quotaUsedBytes": store.upload_quota_used(
            cur, user_id=user_id, problem_id=problem_id, track=track),
        "quotaTotalBytes": store.UPLOAD_QUOTA_BYTES,
    }


def collect_model_files(directory: str, freed: list[tuple[str, int]]) -> None:
    """Delete the on-disk blobs `collect_models` just cleared.

    Runs **after** the transaction committed. A failure is logged and
    swallowed: the row is already cleared, so a leftover file wastes 64 MiB
    until the next collection tries again -- which it will, because the row has
    no content and the file name is derived from the hash. Failing the
    submission instead would punish the player for a `unlink` error.

    `directory` is passed in rather than read from configuration: `versus` may
    not import `dispatch.api` (module split §五), and the caller that writes the
    blob is the same one that knows where it went.
    """
    import logging
    import os

    for digest, _size in freed:
        path = os.path.join(directory, f"{digest}.bin")
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            logging.getLogger(__name__).warning(
                "could not delete collected model %s: %s", path, exc)


def _collect_after_commit(freed: list[tuple[str, int]]) -> None:
    """A caller that did not pass `collected` cannot delete after a commit.

    The production path never comes here: `api/app.py` passes `collected` and
    deletes after the transaction. A direct caller (a test, or a future
    endpoint) has no commit boundary to hook, so it deletes immediately and
    says so in the log -- a rollback from here would restore a row whose file
    is already gone.
    """
    import logging

    logging.getLogger(__name__).warning(
        "collecting %d model file(s) with no `collected` list: the caller has "
        "no commit boundary, so a rollback could restore a row whose file is "
        "gone", len(freed))


# ── matchmaking ──────────────────────────────────────────────────────────────


def get_match(cur, *, user_id: int, problem_id: str, track: str) -> dict:
    row = _active_match(cur, user_id=user_id, track=track)
    return {"match": _match_dict(cur, row) if row else None}


def post_match(cur, *, user_id: int, problem_id: str, track: str,
               now: str) -> dict:
    _require_problem(cur, problem_id)
    require_track(cur, problem_id, track)

    submission = store.active_submission(
        cur, user_id=user_id, problem_id=problem_id, track=track
    )
    if submission is None:
        raise ApiError(409, "no_submission", "先提交代码才能开始匹配")
    if submission["frozen"]:
        raise ApiError(409, "submission_frozen", "代码被冻结，重新提交后才能匹配")

    _require_started(cur, problem_id)
    # Per track, not per person: L48 lets the AI-track and human-track matches
    # run side by side.
    if _active_match(cur, user_id=user_id, track=track):
        raise ApiError(409, "match_already_active",
                       "你在这条赛道上已经有进行中的匹配")

    # No opponent check: a lone player may queue. The match stays queued, holds
    # no gate slot, and can be cancelled -- see docs/server-接口契约.md §三.
    cur.execute(
        "INSERT INTO matches (user_id, problem_id, track, status, queued_at,"
        " games_target) VALUES (?,?,?,'queued',?,?)",
        (user_id, problem_id, track, now, GAMES_PER_MATCH),
    )
    row = _active_match(cur, user_id=user_id, track=track)
    return {"match": _match_dict(cur, row)}


def delete_match(cur, *, user_id: int, problem_id: str, track: str,
                 now: str) -> None:
    row = _active_match(cur, user_id=user_id, track=track)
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


def ladder(cur, *, problem_id: str, track: str, user_id: int | None) -> dict:
    """The ladder as the track's phase says it is: snapshot once ended.

    `status` describes the *track*, not the ladder. `ended` means a frozen
    snapshot exists, and the rows are that snapshot -- which can be empty if
    everyone was frozen when the end time passed (L46).
    """
    _require_problem(cur, problem_id)
    require_track(cur, problem_id, track)
    frozen = track_status(cur, problem_id, track) == "ended"
    return _ladder_payload(
        cur,
        problem_id=problem_id,
        track=track,
        user_id=user_id,
        rows=store.ladder(cur, problem_id=problem_id, track=track,
                          frozen=frozen),
    )


def live_ladder(cur, *, problem_id: str, track: str,
                user_id: int | None) -> dict:
    """The ladder recomputed from `ratings`, even after the track ended.

    Same shape as `ladder`, same `status`. The rows come from the live table
    regardless of whether a snapshot exists, so after an end this is "what the
    standings would be if they were computed now" -- including players the
    snapshot excluded and excluding anyone frozen since (L46).
    """
    _require_problem(cur, problem_id)
    require_track(cur, problem_id, track)
    return _ladder_payload(
        cur,
        problem_id=problem_id,
        track=track,
        user_id=user_id,
        rows=store.live_ladder(cur, problem_id=problem_id, track=track),
    )


def _ladder_payload(cur, *, problem_id: str, track: str, user_id: int | None,
                    rows: list[dict]) -> dict:
    me = None
    if user_id is not None:
        # No special case for a frozen or absent player: they are not on the
        # rows, so `me` stays null. The interface has the track's
        # `myTracks[t].submission.frozen` to explain why.
        name = _username(cur, user_id)
        for row in rows:
            if row.get("username") == name:
                me = {"rank": row["rank"], "rating": row["rating"]}
                break
    return {"status": track_status(cur, problem_id, track),
            "items": rows, "me": me}


def games(
    cur, *, problem_id: str, track: str, page: int, limit: int,
    by: str | None = None,
) -> dict:
    """Finished games on one track. `by` narrows to one player; omitted is all.

    **Login is required** (L52). The feed is not public: an anonymous visitor
    cannot read it even though it names no secrets. L31's "the organiser does
    not look at other people's records" is about the organiser's own restraint,
    not about the door.

    The feed belongs to **a track**, not a problem (L54): a game is a game of
    one contest, and the two contests on a problem share nothing but a
    statement. Reading both is two requests. The rows are neutral (`playerA` /
    `playerB` / the platform's `verdict`), because a feed has no owner to
    decode against; `by=<username>` filters it to one player's games.
    """
    _require_problem(cur, problem_id)
    require_track(cur, problem_id, track)
    if page < 1:
        raise ApiError(400, "bad_request", "page starts at 1")
    if not 1 <= limit <= 100:
        raise ApiError(400, "bad_request", "limit must be between 1 and 100")

    subject = None if by is None else _user_by_name(cur, by)
    return store.games(
        cur, problem_id=problem_id, track=track, page=page, limit=limit,
        by=subject,
    )


def _user_by_name(cur, name: str) -> int:
    """A user id from a username, case-insensitively (the column collation).

    An unknown user is 404 `user_not_found`, not an empty list -- "this person
    does not exist" and "this person has no games" are different answers.
    """
    cur.execute("SELECT id FROM users WHERE username=?", (name,))
    row = cur.fetchone()
    if row is None:
        raise ApiError(404, "user_not_found", "用户不存在")
    return row[0]


def resolve_files(cur, files: dict) -> dict:
    """Turn a record's stored `files` into the `/work` `players` block.

    Since L63 `records.files` holds `{"player_a.py": {"submissionId": 42}}`
    rather than the code itself. This is where the code is read back -- and,
    since the isolate migration, where it is reshaped into the contract's
    per-side object:

        {"a": {"source": ..., "language": "cpp", "modelRef": "/srv/.../17.bin"}}

    **The id is a snapshot.** `submissions` keeps every row forever, so the
    submission a game was created from is the submission the game runs --
    even if the player resubmitted while it was queued. That is the property
    the old per-game copy bought with 121 MB of duplicated text; a foreign key
    buys it with an index lookup.

    **Why the side comes from the filename.** The record was written before
    the language and the submission id were known here, and the filename is
    the only thing that carries both without dispatch having to know what a
    language is. `player_a.cpp` -> side `a`, language `cpp`. An unrecognised
    name is **skipped**: a player's code has exactly one entry point, and
    accepting a second spelling would reopen what Z1 closed.

    Anything that is not a reference is passed through as a literal source
    with no language. That keeps the function usable on records written before
    L63 and on a problem type that supplies literal files; the caller then
    has to give it a language (the versioned default is Python).

    `modelRef` is filled in by the caller, not here: the path root is a
    deployment setting that only `dispatch/api.py` knows.
    """
    players: dict[str, dict] = {}
    for name, value in files.items():
        side, language = _player_file(name)
        if side is None:
            continue
        if isinstance(value, dict) and "submissionId" in value:
            source, model_id = _submission_of(cur, value["submissionId"])
        else:
            source, model_id = value, None
        players[side] = {
            "source": source,
            "language": language,
            # The caller (`dispatch.api.work`) turns this into an absolute
            # path. Kept as the id here because a path needs the models
            # directory, which this module deliberately does not know.
            "modelId": model_id,
        }
    return players


def _player_file(name: str) -> tuple[str | None, str | None]:
    """`player_a.cpp` -> (`"a"`, `"cpp"`); anything else -> `(None, None)`.

    The one place that decides which record filenames are player files. A
    suffix outside the supported languages is refused for both halves, so a
    record cannot smuggle in a language the server does not support.
    """
    stem, _dot, suffix = name.partition(".")
    side = stem[len("player_"):] if stem.startswith("player_") else None
    if side not in ("a", "b"):
        return None, None
    language = _LANGUAGE_BY_SUFFIX.get(suffix)
    if language is None:
        return None, None
    return side, language


def _suffix_table() -> dict[str, str]:
    """`advance.SUFFIX` inverted, so the write side stays the only definition.

    `advance` owns `{"python": ".py", "cpp": ".cpp", "c": ".c"}` because it is
    what *names* the record's files. Inverting it here rather than writing a
    second table means a language added in one place cannot be silently
    unrecognised in the other -- the write side would produce a filename this
    side skips, and the game would dispatch with a missing player.

    Imported lazily: `versus.advance` imports `dispatch.record`, so a module
    level import here would make the whole versus package graph heavier than
    it needs to be for a constant.
    """
    from heurena_server.versus import advance

    return {suffix.lstrip("."): language
            for language, suffix in advance.SUFFIX.items()}


_LANGUAGE_BY_SUFFIX = _suffix_table()


def _submission_of(cur, submission_id: int) -> tuple[str, int | None]:
    """`(code, model_id)` for one submission, or KeyError if it is gone."""
    cur.execute("SELECT code, model_id FROM submissions WHERE id=?",
                (submission_id,))
    row = cur.fetchone()
    if row is None:
        # Cannot happen through the write path (the id came from the same
        # transaction), but a hand-edited row must fail loudly rather than
        # hand the sandbox an empty player.
        raise KeyError(
            f"record refers to submission {submission_id},"
            f" which does not exist")
    return row[0], row[1]


def game_detail(cur, *, problem_id: str, record_id: int) -> dict:
    """One finished game, for a viewer.

    **No track parameter.** A record id is globally unique and belongs to
    exactly one game, so the track is derived, never checked against a second
    source. Two ways to say which game is two ways to be inconsistent.

    404 for an id that is not a finished game **on this problem**. Not 403: a
    client has no business knowing whether the record exists under another
    problem, and the shared id space makes "wrong problem" and "no such
    game" the same answer from the caller's side.
    """
    _require_problem(cur, problem_id)
    detail = store.game_detail(cur, problem_id=problem_id, record_id=record_id)
    if detail is None:
        raise ApiError(404, "game_not_found", "对局不存在")
    return detail


def submission_stats(cur, *, problem_id: str, submission_id: int,
                     viewer_id: int | None = None) -> dict:
    """One program's complete record (L64).

    Not scoped by track in the path: a submission already belongs to exactly
    one (problem, track), so asking for it there and checking again would be
    the same redundancy L59 removed from the game detail.

    **The source is returned to its author only.** Everything else -- the
    record, the digest, when it was in play -- is public, because the ladder
    already publishes the same facts. The program itself is not: reading
    someone else's engine is the one thing this contest asks you not to do.

    `viewer_id` is the caller's user id, or None for an anonymous request.
    A client that wants to edit fetches this endpoint for its own submission
    and gets `code`; the same request from anyone else does not.
    """
    _require_problem(cur, problem_id)
    detail = store.submission_stats(cur, submission_id=submission_id)
    # A submission on another problem is a 404, same answer as one that does
    # not exist -- the shared id space makes them indistinguishable to a
    # client, and that is fine.
    if detail is None or detail["track"] is None:
        raise ApiError(404, "submission_not_found", "提交不存在")
    cur.execute("SELECT 1 FROM submissions s JOIN problems p ON p.id=s.problem_id"
                " WHERE s.id=? AND s.problem_id=?", (submission_id, problem_id))
    if cur.fetchone() is None:
        raise ApiError(404, "submission_not_found", "提交不存在")
    if (viewer_id is not None
            and detail.get("username") == _username(cur, viewer_id)):
        detail["code"] = _code_of(cur, submission_id)
    return detail


def _code_of(cur, submission_id: int) -> str:
    return cur.execute("SELECT code FROM submissions WHERE id=?",
                       (submission_id,)).fetchone()[0]


def stats(cur, *, problem_id: str, track: str | None) -> dict:
    """Counts for a versus problem, or one of its tracks.

    **Public.** These are aggregate numbers over finished games -- how many
    ended by a five, how many by a crash -- and the ladder they summarise is
    public too.

    **No per-player narrowing (L64).** A player's record lives on the ladder
    row (`current`) and in their timeline; a `by` here would answer the same
    question a third way and give `outcomes` a second meaning.

    **Versus problems only.** The histograms read `versus_records`, which an
    engineering problem never writes, so without the kind gate this answered
    `200` with every count at zero -- indistinguishable from a real problem
    nobody has played yet. `no_stats` says the resource is absent for this
    problem, the same way `no_view` says a pack ships no renderer.

    The gate is here and not in `_require_problem` because that helper answers a
    different question -- "does this problem exist" -- for every endpoint in this
    module, including the three shared paths engineering's dispatcher routes here
    after it has already chosen the type (X48).
    """
    _require_problem(cur, problem_id)
    cur.execute("SELECT kind FROM problems WHERE id=?", (problem_id,))
    if cur.fetchone()[0] != versus_type.KIND:
        raise ApiError(404, "no_stats", "这个端点只适用于对战题")
    if track is not None:
        require_track(cur, problem_id, track)
    return store.stats(cur, problem_id=problem_id, track=track,
                       player_id=None,
                       tag_vocabulary=core_api.pack_of(cur, problem_id).stats_tags)


def history(cur, *, problem_id: str, track: str, by: str) -> dict:
    """One player's timeline on a track: submissions and games, merged.

    **Shaped for a chart, not for a table.** Every event carries the timestamp
    and the few numbers a curve needs; the identity fields a list view would
    also want are left out on purpose, so a 1250-event response stays around
    200 KB.

    Two event types:

        submit   {at, submissionId, sizeBytes}
        game     {at, recordId, result, ratingBefore, ratingAfter,
                  submissionId}

    `result` is from **this player's** side -- `win` / `loss` / `draw` /
    `no_contest` -- not the feed's neutral `a_win` / `b_win`: a timeline has
    one subject, so it can afford to say whose game it was.

    `submissionId` on a game is the program *this player* ran, which is what
    makes "did the new code do better" a grouping rather than a guess.

    A player with no submissions and no games gets two empty lists, not a
    404 -- an unknown username is the error case, and `_user_by_name` raises
    it.
    """
    _require_problem(cur, problem_id)
    require_track(cur, problem_id, track)
    subject = _user_by_name(cur, by)
    return store.history(cur, user_id=subject, problem_id=problem_id,
                         track=track)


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


def _require_not_in_match(cur, user_id: int, track: str) -> None:
    row = _active_match(cur, user_id=user_id, track=track)
    if row is None:
        return
    code = "match_in_progress" if row["status"] == "running" else "match_queued"
    raise ApiError(409, code, "排队或对局中不能更换代码")


def _active_match(cur, *, user_id: int, track: str):
    """This person's active match **on this track**.

    One per track, not one per person (L48): an AI-track match does not stop
    a human-track match from being queued.
    """
    cur.execute(
        "SELECT id, track, status, queued_at, started_at FROM matches"
        " WHERE user_id=? AND track=? AND status IN ('queued','running')",
        (user_id, track),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return {"id": row[0], "track": row[1], "status": row[2],
            "queued_at": row[3], "started_at": row[4]}


def _match_dict(cur, row) -> dict:
    cur.execute(
        "SELECT COUNT(*) FROM versus_records v JOIN records r ON r.id=v.record_id"
        " WHERE v.match_id=? AND r.state='finished'"
        "   AND " + outcomes.effective_game_sql("v.verdict"),
        (row["id"],),
    )
    return {
        "id": row["id"],
        "track": row["track"],
        "status": row["status"],
        "queuedAt": row["queued_at"],
        "startedAt": row["started_at"],
        "gamesCompleted": cur.fetchone()[0],
        "gamesTarget": GAMES_PER_MATCH,
    }


def _username(cur, user_id: int) -> str:
    cur.execute("SELECT username FROM users WHERE id=?", (user_id,))
    return cur.fetchone()[0]