"""The FastAPI application: routes, cookies, and the two composition points.

This file is the only place that knows about all three packages. It is also
where two seams are wired:

    HANDLERS = {"versus": settle.apply}   -- what a result means
    core.problems' myTracks/myGames       -- what a problem page shows

Everything else is a thin adapter: read the request, open a transaction, call
one function, serialise the answer.
"""

from __future__ import annotations

import json
import logging

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from heurena_server import config as config_module
from heurena_server.core import accounts, api as core_api, clock, db, errors, problems
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import api as dispatch_api
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.versus import advance as versus_advance
from heurena_server.versus import api as versus_api, settle
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

log = logging.getLogger(__name__)

ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA)

COOKIE = "heurena_session"


def create_app(*, db_path: str, cfg: config_module.Config, problems_dir: str,
               static_dir: str | None = None, conn=None) -> FastAPI:
    """Build the application.

    The SQLite connection is opened lazily, on startup, because it must belong
    to the thread that runs the event loop. Opening it in the caller's thread
    and serving from uvicorn's thread is exactly the mismatch
    `check_same_thread` exists to catch -- and it did.

    `conn` is accepted for tests, which drive the app in one thread.
    """
    dispatch_api.configure(
        handlers={"versus": settle.apply},
        advancers={"versus": versus_advance.on_result},
        problems_dir=problems_dir,
        gate=cfg.max_running_per_problem,
    )
    core_api.configure(problems_dir=problems_dir)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if conn is not None:
            app.state.conn = conn
        else:
            from heurena_server import lifecycle

            app.state.conn = lifecycle.open_and_prepare(
                db_path, problems_dir=problems_dir, schemas=ALL_SCHEMAS
            )
        # Every request path touches the poll registry, so it exists whether or
        # not a scheduler is running. A test that passes its own connection
        # still serves /work, and would otherwise fail with an AttributeError
        # that has nothing to do with what it is testing.
        app.state.polls = {}
        app.state.scheduler = None
        if conn is None:
            import asyncio

            from heurena_server.scheduler import run_forever

            app.state.scheduler = asyncio.create_task(
                run_forever(app.state.conn, cfg)
            )
        try:
            yield
        finally:
            if app.state.scheduler is not None:
                app.state.scheduler.cancel()
            if conn is None:
                app.state.conn.close()

    app = FastAPI(title="Heurena", lifespan=lifespan)
    app.state.cfg = cfg
    app.state.db_path = db_path

    # ── plumbing ─────────────────────────────────────────────────────────────

    @app.exception_handler(errors.ApiError)
    async def _api_error(request: Request, exc: errors.ApiError):
        return JSONResponse(
            status_code=exc.status,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    def body_of(request: Request):
        async def read():
            raw = await request.body()
            try:
                return json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                raise errors.ApiError(400, "bad_request", "请求体不是合法 JSON")

        return read

    def require_json(request: Request) -> None:
        ctype = request.headers.get("content-type", "")
        if not ctype.startswith("application/json"):
            raise errors.ApiError(
                415, "unsupported_media_type", "写操作必须带 Content-Type: application/json"
            )

    def session_token(request: Request) -> str | None:
        return request.cookies.get(COOKIE)

    def current_user(request: Request) -> int | None:
        token = session_token(request)
        if not token:
            return None
        with db.transaction(app.state.conn) as cur:
            return accounts.session_user(cur, token, now=clock.now())

    def require_user(request: Request) -> int:
        user_id = current_user(request)
        if user_id is None:
            raise errors.ApiError(401, "unauthenticated", "请先登录")
        return user_id

    #: Methods that carry a body the server reads. DELETE and POST /logout do
    #: not, so requiring a content type on them would reject a correct request:
    #: no client sends a Content-Type with an empty body.
    _BODYLESS = {("POST", "/api/auth/logout")}

    @app.middleware("http")
    async def _json_content_type(request: Request, call_next):
        # A write with a body must declare it as JSON: an HTML form cannot send
        # that content type, which is what blocks cross-site posts without a
        # CSRF token.
        if request.method in ("POST", "PUT") and (
            request.method, request.url.path
        ) not in _BODYLESS:
            ctype = request.headers.get("content-type", "")
            if not ctype.startswith("application/json"):
                # Read the body before answering, even though the answer does
                # not depend on it. uvicorn closes a connection whose receive
                # buffer still holds unread request bytes, and closing with
                # unread data sends RST rather than FIN -- which destroys the
                # response already queued behind it. A client then sees
                # "connection reset" instead of this 415, and sees it *at
                # random*: the race is between the response and the rest of
                # the upload, so it is rare for a small body and common for a
                # large one. Measured on WSL: 11/200 resets for an 8-byte body,
                # 115/200 for 200 KB, 0/200 when the body was read.
                #
                # This is the only early return in the request path; every
                # other error is raised after the handler has read the body.
                await request.body()
                return JSONResponse(
                    status_code=415,
                    content={"error": {
                        "code": "unsupported_media_type",
                        "message": "写操作必须带 Content-Type: application/json",
                    }},
                )
        return await call_next(request)

    # ── auth ─────────────────────────────────────────────────────────────────

    def _cookie(token: str) -> str:
        attrs = f"{COOKIE}={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age=2592000"
        if cfg.secure_cookies:
            attrs += "; Secure"
        return attrs

    @app.post("/api/auth/register")
    async def register(request: Request):
        payload = await body_of(request)()
        now = clock.now()
        with db.transaction(app.state.conn) as cur:
            user = core_api.register(
                cur,
                invite=payload.get("inviteCode"),
                username=payload.get("username"),
                password=payload.get("password"),
                now=now,
                min_password=cfg.password_min_length,
            )
            token = accounts.issue_token()
            cur.execute(
                "INSERT INTO sessions (token_hash,user_id,created_at,last_seen_at,"
                "expires_at) VALUES (?,?,?,?,?)",
                (accounts.hash_token(token), user["id"], now, now,
                 clock.plus(now, days=cfg.session_ttl_days)),
            )
        return _with_cookie({"user": user}, _cookie(token), 201)

    @app.post("/api/auth/login")
    async def login(request: Request):
        payload = await body_of(request)()
        now = clock.now()
        with db.transaction(app.state.conn) as cur:
            user, token = core_api.login(
                cur,
                username=payload.get("username"),
                password=payload.get("password"),
                now=now,
            )
            cur.execute(
                "UPDATE sessions SET last_seen_at=?, expires_at=?"
                " WHERE token_hash=?",
                (now, clock.plus(now, days=cfg.session_ttl_days),
                 accounts.hash_token(token)),
            )
        return _with_cookie({"user": user}, _cookie(token), 200)

    @app.post("/api/auth/logout")
    async def logout(request: Request):
        with db.transaction(app.state.conn) as cur:
            core_api.logout(cur, token=session_token(request))
        return _with_cookie(None, f"{COOKIE}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0", 204)

    @app.get("/api/auth/me")
    async def me(request: Request):
        with db.transaction(app.state.conn) as cur:
            return core_api.me(cur, token=session_token(request), now=clock.now())

    # ── problems ─────────────────────────────────────────────────────────────

    @app.get("/api/problem")
    async def problems_list():
        with db.transaction(app.state.conn) as cur:
            # "ended" is the versus answer, per track: a frozen ladder exists
            # for it. Core does not know that, so it is passed in here -- the
            # composition point.
            return core_api.list_problems(
                cur, now=clock.now(), tracks_of=versus_api.is_ended
            )

    @app.get("/api/problem/{problem_id}")
    async def problem_detail(problem_id: str):
        """The problem and nothing else (L53).

        **No session is read here at all.** Everything below is public and the
        same for every caller: statement, tracks, times, status. The things
        that belong to "me" -- my submission, my match, my games -- each have
        their own endpoint, and the client fetches them when it has a session.

        An earlier version answered `myTracks: null` for anonymous callers.
        That is gone on purpose: a public page whose response depends on the
        session is awkward to cache, awkward to reason about, and made the
        anonymous case a second shape of the same document.
        """
        with db.transaction(app.state.conn) as cur:
            return core_api.get_problem(
                cur, problem_id=problem_id, now=clock.now(),
                tracks_of=versus_api.is_ended
            )

    @app.get("/api/problem/{problem_id}/resources")
    async def problem_resources(problem_id: str, request: Request):
        require_user(request)
        with db.transaction(app.state.conn) as cur:
            return core_api.get_resources(cur, problem_id=problem_id)

    @app.get("/api/problem/{problem_id}/resources/{name}")
    async def problem_resource(problem_id: str, name: str, request: Request):
        """One resource file, as the file itself.

        Raw bytes with a content type from the extension, not a JSON envelope.
        A client showing a template in an editor, or letting someone download
        it, then has nothing to unwrap; and a resource that is not valid UTF-8
        survives, which it would not inside a JSON string.

        The name is validated by `core_api.get_resource` against the pack's
        declared list, so this cannot read the judge or escape the directory.
        Every failure is still the usual JSON error envelope.
        """
        require_user(request)
        with db.transaction(app.state.conn) as cur:
            resource = core_api.get_resource(
                cur, problem_id=problem_id, name=name)
        return Response(
            content=resource["content"],
            media_type=_media_type(name),
            headers={"Content-Disposition": f'inline; filename="{name}"'},
        )

    @app.get("/api/problem/{problem_id}/view.js")
    async def problem_view(problem_id: str, request: Request):
        """The pack's own renderer, as JavaScript.

        Served as a static module the frontend imports, with a fixed path
        (`view.js`) so the client never has to be told a filename: `meta.json`
        declares it, but there is exactly one per pack and this endpoint is
        its name on the wire.

        Login required, like the resources it sits beside: the renderer knows
        the game's shape, which is not a secret, but there is no reason to
        hand it to an anonymous crawler either.
        """
        require_user(request)
        with db.transaction(app.state.conn) as cur:
            view = core_api.get_view(cur, problem_id=problem_id)
        return Response(
            content=view["content"],
            media_type="text/javascript; charset=utf-8",
            headers={"Content-Disposition": 'inline; filename="view.js"'},
        )

    # ── versus: submissions and matches ──────────────────────────────────────

    @app.get("/api/problem/{problem_id}/tracks/{track}/mysubmission")
    async def get_submission(problem_id: str, track: str, request: Request):
        user_id = require_user(request)
        with db.transaction(app.state.conn) as cur:
            return versus_api.get_submission(
                cur, user_id=user_id, problem_id=problem_id, track=track
            )

    #: The three endpoints that can make a queued match promotable. Each calls
    #: `push_queue` in its own transaction after the write, so the promotion
    #: happens now rather than on the next scheduler tick. All three run it
    #: unconditionally: the promotion depends on the global queue head, so
    #: "this problem changed" does not narrow it down.
    def nudge(cur, now: str) -> None:
        versus_advance.push_queue(
            cur, now=now, gate=cfg.max_running_per_problem)

    @app.put("/api/problem/{problem_id}/tracks/{track}/mysubmission")
    async def put_submission(problem_id: str, track: str, request: Request):
        require_json(request)
        user_id = require_user(request)
        payload = await body_of(request)()
        now = clock.now()
        with db.transaction(app.state.conn) as cur:
            result = versus_api.put_submission(
                cur,
                user_id=user_id,
                problem_id=problem_id,
                track=track,
                code=payload.get("code"),
                now=now,
                max_bytes=cfg.code_max_bytes,
            )
            nudge(cur, now)
        return result

    @app.get("/api/problem/{problem_id}/tracks/{track}/match")
    async def get_match(problem_id: str, track: str, request: Request):
        user_id = require_user(request)
        with db.transaction(app.state.conn) as cur:
            return versus_api.get_match(
                cur, user_id=user_id, problem_id=problem_id, track=track
            )

    @app.post("/api/problem/{problem_id}/tracks/{track}/match", status_code=201)
    async def post_match(problem_id: str, track: str, request: Request):
        user_id = require_user(request)
        now = clock.now()
        with db.transaction(app.state.conn) as cur:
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

    @app.delete("/api/problem/{problem_id}/tracks/{track}/match")
    async def delete_match(problem_id: str, track: str, request: Request):
        user_id = require_user(request)
        now = clock.now()
        with db.transaction(app.state.conn) as cur:
            versus_api.delete_match(
                cur, user_id=user_id, problem_id=problem_id, track=track,
                now=now
            )
            nudge(cur, now)
        return Response(status_code=204)

    @app.get("/api/problem/{problem_id}/tracks/{track}/ladder")
    async def ladder(problem_id: str, track: str, request: Request):
        user_id = current_user(request)
        with db.transaction(app.state.conn) as cur:
            return versus_api.ladder(
                cur, problem_id=problem_id, track=track, user_id=user_id
            )

    @app.get("/api/problem/{problem_id}/tracks/{track}/ladder/live")
    async def ladder_live(problem_id: str, track: str, request: Request):
        user_id = current_user(request)
        with db.transaction(app.state.conn) as cur:
            return versus_api.live_ladder(
                cur, problem_id=problem_id, track=track, user_id=user_id
            )

    @app.get("/api/problem/{problem_id}/tracks/{track}/games")
    async def games(problem_id: str, track: str, request: Request,
                    page: int = 1, limit: int = 20, by: str | None = None):
        # Login required (L52): the feed is not public, even though `by` is
        # optional. Without `by` it is the whole track's games.
        require_user(request)
        with db.transaction(app.state.conn) as cur:
            return versus_api.games(
                cur, problem_id=problem_id, track=track,
                page=page, limit=limit, by=by,
            )

    # ── sandbox ──────────────────────────────────────────────────────────────

    def bearer(request: Request) -> str:
        header = request.headers.get("authorization", "")
        if not header.startswith("Bearer "):
            raise errors.ApiError(401, "unauthorized", "missing bearer token")
        return header[len("Bearer "):]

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
        require_user(request)
        with db.transaction(app.state.conn) as cur:
            return versus_api.history(
                cur, problem_id=problem_id, track=track, by=by,
            )

    @app.get("/api/problem/{problem_id}/stats")
    async def problem_stats(problem_id: str, track: str | None = None):
        """Counts over finished games: the whole problem, or one track.

        **No per-player mode.** A player's record is a different resource
        with its own shape -- the ladder row's `current` block, or one game
        list -- and folding it in here produced two meanings for one set of
        keys (L64). Asking for a person here is not a filter, it is a
        different question.

        Not login-gated: the numbers summarise the same games the ladder
        shows, and the ladder is public.
        """
        with db.transaction(app.state.conn) as cur:
            return versus_api.stats(
                cur, problem_id=problem_id, track=track
            )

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
        viewer_id = current_user(request)
        with db.transaction(app.state.conn) as cur:
            return versus_api.submission_stats(
                cur, problem_id=problem_id, submission_id=submission_id,
                viewer_id=viewer_id)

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
        require_user(request)
        with db.transaction(app.state.conn) as cur:
            return versus_api.game_detail(
                cur, problem_id=problem_id, record_id=record_id
            )

    @app.get("/api/sandbox/work")
    async def sandbox_work(request: Request):
        token = bearer(request)
        import asyncio

        # S37: one long poll per token. A second one means the first is dead or
        # wedged -- after a network break the TCP connection can linger for
        # minutes -- so the new one wins and the old answers 204 immediately.
        # Without this a reconnecting sandbox would wait out the full hold while
        # its ghost held the slot.
        superseded = asyncio.Event()
        previous = app.state.polls.get(token)
        if previous is not None:
            previous.set()
        app.state.polls[token] = superseded

        try:
            elapsed = 0.0
            while not superseded.is_set() and elapsed < cfg.long_poll_hold_seconds:
                with db.transaction(app.state.conn) as cur:
                    dispatch = dispatch_api.work(
                        cur, token=token, now=clock.now(),
                        grace_seconds=cfg.key_grace_seconds,
                        # A record may store submission ids rather than code
                        # (L63); this is where the two halves meet, which is
                        # why the resolver is injected here and not imported.
                        resolve_files=versus_api.resolve_files,
                    )
                if dispatch is not None:
                    # The Date header is the dispatch moment, not now (S80).
                    # It is set here as a request-scope value and rewritten by
                    # the Date middleware below, because uvicorn appends its own
                    # Date as the response goes out -- assigning on the Response
                    # object would leave two values in the header, and
                    # `parsedate_to_datetime` reads the first after ignoring the
                    # second's timezone. That cost an 8-hour skew and made every
                    # evaluation wall-kill one second in.
                    request.scope["heurena.date"] = _http_date(
                        dispatch.dispatched_at
                    )
                    return JSONResponse(content=dispatch.payload)
                # Wait on either a new poll arriving or the retry interval.
                try:
                    await asyncio.wait_for(superseded.wait(),
                                           timeout=cfg.long_poll_retry_seconds)
                except asyncio.TimeoutError:
                    pass
                elapsed += cfg.long_poll_retry_seconds
            return Response(status_code=204)
        finally:
            if app.state.polls.get(token) is superseded:
                app.state.polls.pop(token, None)

    @app.post("/api/sandbox/result")
    async def sandbox_result(request: Request):
        token = bearer(request)
        payload = await body_of(request)()
        with db.transaction(app.state.conn) as cur:
            status = dispatch_api.result(
                cur, token=token, body=payload, now=clock.now()
            )
        if status == "expired":
            return JSONResponse(
                status_code=409, content={"error": {"code": "key_expired"}}
            )
        return {"ok": True}

    @app.get("/api/sandbox/status")
    async def sandbox_status():
        """Which sandboxes are connected. **public.**

        Public because it reveals nothing sensitive -- labels an operator
        chose, and timestamps -- and because the people who need it (someone
        debugging "why is nothing being evaluated?") may not have a login yet.
        It is the only operational endpoint, so it is also the one a
        monitoring script polls.

        A sandbox is "online" if it polled within the last
        `SANDBOX_ONLINE_WINDOW_SECONDS`; see that constant for why the window
        is what it is.
        """
        with db.transaction(app.state.conn) as cur:
            return {"items": dispatch_api.sandbox_status(cur, now=clock.now())}

    # ── static + SPA fallback ────────────────────────────────────────────────

    # A pure ASGI middleware, not an http one: `call_next` hands back a
    # streaming response whose own send is where the final header list is
    # decided, so wrapping at the ASGI layer is the only place that can replace
    # the Date uvicorn appends.
    app.add_middleware(DateHeaderMiddleware)

    if static_dir:
        app.mount("/assets", StaticFiles(directory=f"{static_dir}/assets"), name="assets")

        @app.get("/{path:path}")
        async def spa(path: str):
            import os

            if path.startswith("api/"):
                raise errors.ApiError(404, "not_found", "no such endpoint")
            index = os.path.join(static_dir, "index.html")
            if os.path.isfile(index):
                with open(index, encoding="utf-8") as f:
                    return Response(content=f.read(), media_type="text/html")
            return PlainTextResponse("frontend not built", status_code=404)

    return app


def _with_cookie(content, cookie: str, status: int):
    response = Response(status_code=status) if content is None else JSONResponse(
        content=content, status_code=status
    )
    response.headers.append("set-cookie", cookie)
    return response


class DateHeaderMiddleware:
    """Emit exactly one Date header: the dispatch moment, when there is one.

    Why this exists: Starlette and uvicorn each add a Date on the way out.
    Setting `response.headers["Date"]` appends a third value, so the wire header
    reads "Thu, 19 Nov 2026 05:26:05 GMT, Thu, 19 Nov 2026 05:26:05 GMT". A
    client parsing that takes the first value and ignores the timezone of the
    second, which produced an elapsed of 28800 s (a UTC+8 offset) and made every
    evaluation wall-kill one second after it started.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def emit(message):
            if message["type"] == "http.response.start":
                wanted = scope.get("heurena.date")
                headers = [
                    (name, value)
                    for name, value in message["headers"]
                    if name.lower() != b"date"
                ]
                if wanted is not None:
                    headers.append((b"date", wanted.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, emit)


#: Content types for the file extensions a problem pack is likely to hold.
#: Deliberately a short explicit table rather than `mimetypes.guess_type`:
#: that one consults the host's registry and can answer differently on two
#: machines, which would make the same API behave differently per deployment.
_RESOURCE_TYPES = {
    ".py": "text/x-python; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".c": "text/x-c; charset=utf-8",
    ".cpp": "text/x-c++; charset=utf-8",
    ".rs": "text/x-rust; charset=utf-8",
    ".java": "text/x-java; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".h": "text/x-c; charset=utf-8",
    ".ino": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
}

_DEFAULT_RESOURCE_TYPE = "text/plain; charset=utf-8"


def _media_type(name: str) -> str:
    """What to label a resource file with, from its extension.

    `text/plain` for anything unrecognised, never `application/octet-stream`:
    every resource in a pack is source or data a person is meant to read, and
    a browser that gets `text/plain` displays it instead of offering a
    download.
    """
    import os

    return _RESOURCE_TYPES.get(os.path.splitext(name)[1].lower(),
                               _DEFAULT_RESOURCE_TYPE)


def _http_date(moment: str) -> str:
    """ISO-8601 UTC -> RFC 7231, which is what the Date header carries."""
    return clock.parse(moment).strftime("%a, %d %b %Y %H:%M:%S GMT")
