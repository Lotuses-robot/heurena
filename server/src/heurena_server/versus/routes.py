"""Every versus endpoint, registered as one unit (X12).

A problem type owns its HTTP surface. `api/app.py` stays the composition
point -- it decides *that* versus exists, resolves deployment paths, and owns
the request plumbing every type shares -- but the handlers themselves live
here, so a second type adds its own `routes.register` instead of editing the
versus ones.

The shared pieces arrive as parameters rather than imports because each is a
closure over `create_app`'s state: `query` owns where the SQLite connection
lives and the auth helpers read the session cookie. Importing or re-deriving
either would be a second truth that drifts.

**Three paths that used to be here now live in `engineering/routes.py`**
(`mysubmission` GET/PUT, `ladder` GET). They are the same URL for every
problem type, so one dispatcher serves them all. See the note inside
`register`, and `api/app.py`'s call site for why engineering registers first.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import Response

from heurena_server.versus import advance as versus_advance
from heurena_server.versus import api as versus_api


def register(app: FastAPI, *, cfg, clock, query, require_user,
             current_user) -> None:
    """Register every versus route on `app`."""

    #: The three endpoints that can make a queued match promotable. Each calls
    #: `push_queue` in its own transaction after the write, so the promotion
    #: happens now rather than on the next scheduler tick. All three run it
    #: unconditionally: the promotion depends on the global queue head, so
    #: "this problem changed" does not narrow it down.
    def nudge(cur, now: str) -> None:
        versus_advance.push_queue(
            cur, now=now, gate=cfg.max_running_per_problem)

    # ── what is NOT here ─────────────────────────────────────────────────────
    #
    # `GET/PUT .../mysubmission` and `GET .../ladder` live in
    # `engineering/routes.py`, not here. Those three paths are byte-for-byte
    # the same for every problem type (the contract puts them all under
    # `/tracks/{track}/...`), and FastAPI answers a path with the first route
    # that matches. Registering a versus copy as well would leave four routes
    # whose handlers can never run -- measured 2026-11-29: the probe in
    # `.scratch/probe_route_shadow.py` found exactly that, and dead code that
    # looks alive is worse than absent code.
    #
    # The engineering module's handlers read `problems.kind` and call
    # `versus_api` for a versus problem, which is why Engineering's register
    # must run first. `api/app.py` says so at the call site.

    @app.get("/api/problem/{problem_id}/tracks/{track}/match")
    async def get_match(problem_id: str, track: str, request: Request):
        user_id = await require_user(request)
        def work(cur):
            return versus_api.get_match(
                cur, user_id=user_id, problem_id=problem_id, track=track
            )
        return await query(request, work)

    @app.post("/api/problem/{problem_id}/tracks/{track}/match", status_code=201)
    async def post_match(problem_id: str, track: str, request: Request):
        user_id = await require_user(request)
        now = clock.now()
        def work(cur):
            versus_api.post_match(
                cur, user_id=user_id, problem_id=problem_id, track=track,
                now=now
            )
            # Promote *before* reading the response. With an opponent already
            # in the pool this match becomes running right here, and the
            # caller must be told that: answering `queued` and then flipping
            # to running a moment later is a lie the client cannot detect.
            nudge(cur, now)
            # Re-read: the state is what it is after the nudge.
            return versus_api.get_match(
                cur, user_id=user_id, problem_id=problem_id, track=track)
        return await query(request, work)

    @app.delete("/api/problem/{problem_id}/tracks/{track}/match")
    async def delete_match(problem_id: str, track: str, request: Request):
        user_id = await require_user(request)
        now = clock.now()
        def work(cur):
            versus_api.delete_match(
                cur, user_id=user_id, problem_id=problem_id, track=track,
                now=now
            )
            nudge(cur, now)
        await query(request, work)
        return Response(status_code=204)

    @app.get("/api/problem/{problem_id}/tracks/{track}/ladder/live")
    async def ladder_live(problem_id: str, track: str, request: Request):
        user_id = await current_user(request)
        def work(cur):
            return versus_api.live_ladder(
                cur, problem_id=problem_id, track=track, user_id=user_id
            )
        return await query(request, work)

    @app.get("/api/problem/{problem_id}/tracks/{track}/games")
    async def games(problem_id: str, track: str, request: Request,
                    page: int = 1, limit: int = 20, by: str | None = None):
        # Login required (L52): the feed is not public, even though `by` is
        # optional. Without `by` it is the whole track's games.
        await require_user(request)
        def work(cur):
            return versus_api.games(
                cur, problem_id=problem_id, track=track,
                page=page, limit=limit, by=by,
            )
        return await query(request, work)

    @app.get("/api/problem/{problem_id}/tracks/{track}/history")
    async def track_history(problem_id: str, track: str, request: Request,
                            by: str):
        """One player's timeline on a track: submissions and games, merged.

        **Every event a chart needs, nothing else.** No pagination: the whole
        series is what a curve is drawn from, and the largest player here has
        1250 events -- about 200 KB.

        `result` is stated from the player's side (`win` / `loss`), unlike the
        track feed's neutral `a_win` / `b_win`: a timeline has one subject.

        **`by` is required.** A timeline belongs to one player; a merged feed
        of everybody's events is not a thing anyone plots.
        """
        await require_user(request)
        def work(cur):
            return versus_api.history(
                cur, problem_id=problem_id, track=track, by=by,
            )
        return await query(request, work)

    @app.get("/api/problem/{problem_id}/stats")
    async def problem_stats(problem_id: str, request: Request,
                            track: str | None = None):
        """Counts over finished games: the whole problem, or one track.

        **No per-player mode.** A player's record is a different resource
        with its own shape -- the ladder row's `current` block, or one game
        list -- and folding it in here produced two meanings for one set of
        keys (L64). Asking for a person here is not a filter, it is a
        different question.

        Not login-gated: the numbers summarise the same games the ladder
        shows, and the ladder is public.
        """
        def work(cur):
            return versus_api.stats(
                cur, problem_id=problem_id, track=track
            )
        return await query(request, work)

    @app.get("/api/problem/{problem_id}/submission/{submission_id}")
    async def submission_detail(problem_id: str, submission_id: int,
                                request: Request):
        """One program: its identity and its complete record (L64).

        The path *is* the resource, and it is **singular** like
        `/record/{recordId}` and `/tracks/{track}/submission`: there is no
        collection endpoint. A submission is reached by its id or through a
        player's history, and a bare listing would either publish everyone's
        programs or return nothing useful. FastAPI answers 404 for the bare
        path; that is the intended answer, not a gap.
        """
        # Optional login: anonymous readers get the public record, the
        # author also gets `code` (L64).
        viewer_id = await current_user(request)
        def work(cur):
            return versus_api.submission_stats(
                cur, problem_id=problem_id, submission_id=submission_id,
                viewer_id=viewer_id)
        return await query(request, work)

    @app.get("/api/problem/{problem_id}/record/{record_id}")
    async def game_detail(problem_id: str, record_id: int, request: Request):
        """One finished game, addressed by its record id.

        **No track segment.** A record id is globally unique and a game
        belongs to exactly one track, so a `{track}` in the path could only
        agree or 404 -- never add information. The response carries `track`
        for a client that wants to know which contest it was.

        The problem stays in the path because the response's `data` is the
        **pack's** shape (L57): "a record of gomoku" and "a record of some
        other problem" are different resources even though the id space is
        shared.

        Login required, like the feed it belongs to (L52).
        """
        await require_user(request)
        def work(cur):
            return versus_api.game_detail(
                cur, problem_id=problem_id, record_id=record_id
            )
        return await query(request, work)
