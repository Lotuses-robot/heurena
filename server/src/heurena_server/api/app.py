"""The FastAPI application: routes, cookies, and the composition points.

This file is the only place that knows about all three packages. It is also
where the seams are wired:

    HANDLERS = {"versus": settle.apply}   -- what a result means
    core.problems' myTracks/myGames       -- what a problem page shows
    versus.routes.register(app, ...)      -- versus's own HTTP surface (X12)

The routes that remain here are the ones a problem type does not own: auth,
the problem list/detail/resources/view, and the sandbox endpoints. A type's
handlers live in its package; this file only decides that the type exists and
hands it the plumbing every handler shares.
"""

from __future__ import annotations

import json
import logging

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import (FileResponse, JSONResponse, PlainTextResponse,
                               Response, StreamingResponse)
from fastapi.staticfiles import StaticFiles

from heurena_server import config as config_module
from heurena_server.core import accounts, api as core_api, clock, db, errors, events, problems
from heurena_server.core import login_limit
from heurena_server.core.schema import SCHEMA as CORE_SCHEMA
from heurena_server.dispatch import api as dispatch_api
from heurena_server.dispatch.schema import SCHEMA as DISPATCH_SCHEMA
from heurena_server.engineering import advance as engineering_advance
from heurena_server.engineering import resolve as engineering_resolve
from heurena_server.engineering import routes as engineering_routes
from heurena_server.engineering import settle as engineering_settle
from heurena_server.engineering import type as engineering_type
from heurena_server.engineering.schema import SCHEMA as ENGINEERING_SCHEMA
from heurena_server.versus import advance as versus_advance
from heurena_server.versus import api as versus_api
from heurena_server.versus import routes as versus_routes
from heurena_server.versus import settle
from heurena_server.versus import type as versus_type
from heurena_server.versus.rules import languages as versus_languages
from heurena_server.versus.schema import SCHEMA as VERSUS_SCHEMA

log = logging.getLogger(__name__)

#: Order is dependency order: every later schema may reference an earlier one.
#: Engineering references `problems` (core) and `records` (dispatch), so it
#: comes after both; it does not reference versus, but living last keeps the
#: "types after the shared layers" reading simple.
ALL_SCHEMAS = (CORE_SCHEMA, DISPATCH_SCHEMA, VERSUS_SCHEMA, ENGINEERING_SCHEMA)

COOKIE = "heurena_session"

#: How much of a database-held model one streaming read pulls. A model is at
#: most 64 MiB; this is the unit that keeps that size out of memory.
MODEL_CHUNK_BYTES = 1 << 20


def create_app(*, db_path: str, cfg: config_module.Config, problems_dir: str,
               static_dir: str | None = None, conn=None,
               models_dir: str | None = None) -> FastAPI:
    """Build the application.

    The SQLite connection is opened lazily, on startup, because it must belong
    to the thread that runs the event loop. Opening it in the caller's thread
    and serving from uvicorn's thread is exactly the mismatch
    `check_same_thread` exists to catch -- and it did.

    `conn` is accepted for tests, which drive the app in one thread.

    `models_dir` is where `model.bin` blobs live. The sandbox downloads them
    from `/api/sandbox/model/{hash}`, so this path never leaves the server.
    Defaulted from the configuration so a deployment sets it in one place.
    """
    dispatch_api.configure(
        handlers={"versus": settle.apply,
                  "engineering": engineering_settle.apply},
        advancers={"versus": versus_advance.on_result,
                   "engineering": engineering_advance.on_result},
        problems_dir=problems_dir,
        gate=cfg.max_running_per_problem,
        prefetch_bytes_per_second=cfg.prefetch_bytes_per_second,
        prefetch_margin_seconds=cfg.prefetch_margin_seconds,
    )
    # What core needs from a problem type: how to register its time events,
    # and how to say what phase each track is in. The HTTP surface, the
    # resolver and the settlement handler are wired above, against the
    # registries that own them -- one object, four seams, and this is the one
    # core owns.
    #
    # **The registration is a callable passed into startup, not a call here.**
    # `lifecycle.open_and_prepare` empties the event registry (a restart may
    # inherit one), and a registration made now would be wiped before the
    # loader asks which type answers for a pack -- the measured result was
    # `no problems loaded` and an empty platform. Passing the callback lets the
    # composition point still decide *which* types exist while startup decides
    # *when* they are registered.
    def register_types() -> None:
        events.register("versus", versus_type)
        events.register("engineering", engineering_type)

    # **Registered here too, for the test path.** A test passes its own `conn`
    # and never enters `lifespan`, so nothing would register the types and
    # `list_problems` would degrade every status to `ongoing`. The lifespan
    # re-runs `register_types` after its `reset`, so production ends at the
    # same state; here it is idempotent and only serves callers that skip
    # startup.
    register_types()
    dispatch_api.configure_models_dir(
        models_dir if models_dir is not None else cfg.models_dir)
    core_api.configure(problems_dir=problems_dir)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if conn is not None:
            # A test that drives the app in one thread. Its connection is
            # already on this thread, so it is used directly -- wrapping it in
            # a worker thread would trip `check_same_thread`.
            app.state.database = None
            app.state.conn = conn
        else:
            from heurena_server import lifecycle
            from heurena_server.core.database import Database

            # The connection is opened on the database worker thread, not
            # here: `db.connect` sets `check_same_thread`, so whichever thread
            # creates it must be the one that uses it for the process's life.
            # That thread is the only one that ever touches it (L66).
            app.state.database = Database(
                lambda: lifecycle.open_and_prepare(
                    db_path, problems_dir=problems_dir, schemas=ALL_SCHEMAS,
                    register_types=register_types,
                )
            )
            app.state.conn = None
        # Every request path touches the poll registry, so it exists whether or
        # not a scheduler is running. A test that passes its own connection
        # still serves /work, and would otherwise fail with an AttributeError
        # that has nothing to do with what it is testing.
        app.state.polls = {}
        app.state.scheduler = None
        if conn is None:
            import asyncio

            from heurena_server.scheduler import run_forever

            # Readiness: the first `run` creates the connection. Doing it
            # before the scheduler starts means a bad database still fails at
            # startup rather than on the first request.
            await app.state.database.run(lambda cur: None)
            app.state.scheduler = asyncio.create_task(
                run_forever(app.state.database, cfg, limiter)
            )
        try:
            yield
        finally:
            if app.state.scheduler is not None:
                app.state.scheduler.cancel()
            if app.state.database is not None:
                app.state.database.close()

    app = FastAPI(title="Heurena", lifespan=lifespan)
    app.state.cfg = cfg
    app.state.db_path = db_path

    # In memory, per process. One worker (see `__main__`), so one set of
    # counters -- a second worker would give an attacker twice the allowance.
    limiter = login_limit.LoginLimiter(
        attempts=cfg.login_attempts,
        window_seconds=cfg.login_window_seconds,
        block_seconds=cfg.login_block_seconds,
    )
    app.state.limiter = limiter

    # ── the one way a route touches the database ─────────────────────────────

    async def query(request: Request, work):
        """Run `work(cur)` in a transaction, off the event loop.

        Every route below goes through this. Two modes, and the difference is
        only where the connection lives:

        * **serving** -- `app.state.database` owns the connection on its own
          thread, and `await` hands the work to it. This is what keeps a slow
          query from stopping every other request.
        * **tests** -- a connection was passed to `create_app`, already on the
          caller's thread. It is used directly, synchronously, because handing
          it to a worker would trip `check_same_thread`.

        The synchronous branch blocks, which is correct there: a test drives
        one request at a time.
        """
        database = app.state.database
        if database is None:
            with db.transaction(app.state.conn) as cur:
                return work(cur)
        return await database.run(work)

    # ── plumbing ─────────────────────────────────────────────────────────────

    @app.exception_handler(errors.ApiError)
    async def _api_error(request: Request, exc: errors.ApiError):
        return JSONResponse(
            status_code=exc.status,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    def client_ip(request: Request) -> str:
        """Who to count this request against.

        `request.client.host` is the socket's peer -- behind a reverse proxy
        that is the proxy, so every user would share one counter. The header
        fixes that and is also why it is conditional: a client can send
        `X-Forwarded-For` just as easily as a proxy can, so believing it
        without a proxy in front hands the attacker a fresh identity per
        request. `cfg.trust_forwarded_for` is the switch, and it defaults off.
        """
        if cfg.trust_forwarded_for:
            forwarded = request.headers.get("x-forwarded-for")
            if forwarded:
                # The left-most entry is the original client; the rest are
                # proxies that appended themselves.
                return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def body_of(request: Request):
        """The JSON body, or {} when there is none -- capped at `json_max_bytes`.

        **The cap is checked before the body is read.** `await request.body()`
        reads whatever the client sent into memory, so a 2 GB body is a 2 GB
        allocation before any handler sees it. `Content-Length` is the cheap
        check; a chunked request has none, so the streamed read counts too.

        Over the limit is a 413, not a 400: the request was well-formed, it was
        too big, and saying so lets a client fix it.
        """
        async def read():
            declared = request.headers.get("content-length")
            if declared is not None:
                try:
                    if int(declared) > cfg.json_max_bytes:
                        raise errors.ApiError(
                            413, "body_too_large",
                            f"请求体超过 {cfg.json_max_bytes} 字节")
                except ValueError:
                    raise errors.ApiError(
                        400, "bad_request", "Content-Length 不是整数") from None

            chunks: list[bytes] = []
            total = 0
            async for chunk in request.stream():
                total += len(chunk)
                if total > cfg.json_max_bytes:
                    raise errors.ApiError(
                        413, "body_too_large",
                        f"请求体超过 {cfg.json_max_bytes} 字节")
                chunks.append(chunk)

            raw = b"".join(chunks)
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

    async def current_user(request: Request) -> int | None:
        token = session_token(request)
        if not token:
            return None
        return await query(
            request,
            lambda cur: accounts.session_user(cur, token, now=clock.now()),
        )

    async def require_user(request: Request) -> int:
        user_id = await current_user(request)
        if user_id is None:
            raise errors.ApiError(401, "unauthenticated", "请先登录")
        return user_id

    #: Methods that carry a body the server reads. DELETE and POST /logout do
    #: not, so requiring a content type on them would reject a correct request:
    #: no client sends a Content-Type with an empty body.
    _BODYLESS = {("POST", "/api/auth/logout")}

    def _is_multipart_upload(request: Request) -> bool:
        """Whether this request is the submission upload, in multipart form.

        Matched on the **path suffix** rather than an exact string: the route
        has `{problem_id}` and `{track}` in it, and the paths are the ones that
        end in `/mysubmission`. Only that endpoint accepts multipart; a
        multipart body sent anywhere else is still refused with 415, which is
        what keeps the CSRF story to one route.
        """
        if request.method != "PUT":
            return False
        if not request.url.path.endswith("/mysubmission"):
            return False
        return request.headers.get("content-type", "").startswith(
            "multipart/form-data")

    @app.middleware("http")
    async def _json_content_type(request: Request, call_next):
        # A write with a body must declare it as JSON: an HTML form cannot send
        # that content type, which is what blocks cross-site posts without a
        # CSRF token. The one exception is the submission upload, which takes
        # multipart as well -- a browser form upload is exactly what that format
        # is for, and it is still blocked from cross-site use by `SameSite=Lax`
        # plus the same-origin rule (docs/api.md).
        if request.method in ("POST", "PUT") and (
            request.method, request.url.path
        ) not in _BODYLESS and not _is_multipart_upload(request):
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
                # large one. Measured on Linux: 11/200 resets for an 8-byte
                # body, 115/200 for 200 KB, 0/200 when the body was read.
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
        def work(cur):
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
            return user, token
        user, token = await query(request, work)
        return _with_cookie({"user": user}, _cookie(token), 201)

    @app.post("/api/auth/login")
    async def login(request: Request):
        payload = await body_of(request)()
        now = clock.now()
        # Before the password is checked: a blocked client must not cost an
        # scrypt verification, or the limiter becomes the amplifier.
        who = client_ip(request)
        wait = limiter.retry_after(who)
        if wait is not None:
            raise errors.ApiError(
                429, "too_many_attempts",
                f"登录尝试太频繁，{wait} 秒后再试")
        def work(cur):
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
            return user, token
        try:
            user, token = await query(request, work)
        except errors.ApiError as exc:
            if exc.status == 401:
                limiter.record_failure(who)
            raise
        limiter.record_success(who)
        return _with_cookie({"user": user}, _cookie(token), 200)

    @app.post("/api/auth/logout")
    async def logout(request: Request):
        def work(cur):
            core_api.logout(cur, token=session_token(request))
        await query(request, work)
        return _with_cookie(None, f"{COOKIE}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0", 204)

    @app.get("/api/auth/me")
    async def me(request: Request):
        def work(cur):
            return core_api.me(cur, token=session_token(request), now=clock.now())
        return await query(request, work)
    # ── problems ─────────────────────────────────────────────────────────────

    @app.get("/api/problem")
    async def problems_list(request: Request):
        def work(cur):
            # The phase comes from the problem type through `core.events`;
            # core does not know what "ended" means for any of them. The type
            # is registered once in `create_app`, below.
            return core_api.list_problems(cur, now=clock.now())
        return await query(request, work)
    @app.get("/api/problem/{problem_id}")
    async def problem_detail(problem_id: str, request: Request):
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
        def work(cur):
            detail = core_api.get_problem(
                cur, problem_id=problem_id, now=clock.now()
            )
            # The languages a submission may name. **Not** a property of the
            # problem -- every problem offers the same set -- but the submit
            # form needs the list, and this is the request the page already
            # makes. Added here rather than in `core_api` because the list
            # lives in the versus rules, and core must not import versus
            # (docs/server-模块划分.md §五).
            detail["languages"] = sorted(versus_languages.SUPPORTED)
            return detail
        return await query(request, work)
    @app.get("/api/problem/{problem_id}/resources")
    async def problem_resources(problem_id: str, request: Request):
        await require_user(request)
        def work(cur):
            return core_api.get_resources(cur, problem_id=problem_id)
        return await query(request, work)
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
        await require_user(request)
        def work(cur):
            return core_api.get_resource(
                cur, problem_id=problem_id, name=name)
        resource = await query(request, work)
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
        await require_user(request)
        def work(cur):
            return core_api.get_view(cur, problem_id=problem_id)
        view = await query(request, work)
        return Response(
            content=view["content"],
            media_type="text/javascript; charset=utf-8",
            headers={"Content-Disposition": 'inline; filename="view.js"'},
        )

    # ── engineering ──────────────────────────────────────────────────────────
    #
    # **Registered before versus, and that order is load-bearing.** Three of
    # engineering's paths are byte-for-byte versus's (`mysubmission` GET/PUT and
    # `ladder`), because the contract puts every type under the same
    # `/tracks/{track}/...` shape. FastAPI answers a path with the first route
    # that matches it, so engineering's handlers -- which dispatch on
    # `problems.kind` and call versus's API for a versus problem -- have to be
    # the ones that match. Registered the other way round, versus's handler
    # would win the path and an engineering submission would be written to
    # versus's table. See `engineering/routes.py`'s module docstring.
    engineering_routes.register(
        app,
        cfg=cfg,
        clock=clock,
        query=query,
        require_user=require_user,
        current_user=current_user,
        body_of=body_of,
        require_json=require_json,
        models_dir_of=dispatch_api.models_dir,
    )

    # ── versus ───────────────────────────────────────────────────────────────
    #
    # The handlers live in versus's own package (X12): a type owns its HTTP
    # surface. What is handed over here is the plumbing above -- `query` owns
    # where the connection lives, the auth helpers read the cookie, `body_of`
    # carries the body cap -- plus the resolved model directory. They are
    # closures over this function's state, so passing them is the only way to
    # share one implementation instead of growing a second.
    versus_routes.register(
        app,
        cfg=cfg,
        clock=clock,
        query=query,
        require_user=require_user,
        current_user=current_user,
    )

    # ── sandbox ──────────────────────────────────────────────────────────────
    def bearer(request: Request) -> str:
        header = request.headers.get("authorization", "")
        if not header.startswith("Bearer "):
            raise errors.ApiError(401, "unauthorized", "missing bearer token")
        return header[len("Bearer "):]

    def resolve_files(cur, files: dict) -> dict:
        """Read a record's `files` with the resolver its problem type owns.

        **The record's shape is the only signal `dispatch.work` hands over.**
        A versus record names its files `player_a.*` / `player_b.*`; an
        engineering record names its one file `main.*` (X11: the resolver is
        per type, and the filename is what tells them apart). Choosing here,
        at the composition point, is what keeps `dispatch` from importing
        either type -- it receives one callable and calls it, as it always has.

        The alternative the spec sketched -- a `resolvers={kind: fn}` registry
        inside `dispatch.work` -- is the same decision moved one layer down and
        needs `work` to learn `problems.kind`. Reading the shape is exact for
        both types today (versus never writes `main.*`, engineering never
        writes `player_*`), and a record with neither resolves to an empty
        player set, which the driver rejects loudly rather than running the
        wrong code.
        """
        if any(name.startswith("main.") for name in files):
            return engineering_resolve.resolve_files(cur, files)
        return versus_api.resolve_files(cur, files)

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
                def work(cur):
                    return dispatch_api.work(
                        cur, token=token, now=clock.now(),
                        grace_seconds=cfg.key_grace_seconds,
                        # A record may store submission ids rather than code
                        # (L63); this is where the two halves meet, which is
                        # why the resolver is injected here and not imported.
                        # `resolve_files` above picks the type by file shape
                        # (X11).
                        resolve_files=resolve_files,
                    )
                # One short transaction per attempt, not one around the wait:
                # holding `BEGIN IMMEDIATE` for the 30-second hold would block
                # every writer in the process.
                dispatch = await query(request, work)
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

    @app.get("/api/sandbox/model/{digest}")
    async def sandbox_model(request: Request, digest: str):
        """The bytes of one model, for a sandbox that a dispatch named.

        Every evaluation carries the model's sha256 and nothing else, so this
        is how the file reaches a machine that shares no filesystem with this
        one (contract §1.3 ①). The token is the same whitelist `/work` uses:
        a sandbox that can claim records can read the models those records
        carry.

        Two sources, in order, because both exist in the wild. A fresh upload
        has a file under `models_dir`; a migrated database has only the
        `content` BLOB. **Both are streamed** -- a 64 MiB `read()` on the ECS
        instance is the kind of allocation that takes the process out.
        """
        token = bearer(request)
        info = await query(request, lambda cur: dispatch_api.model_access(
            cur, token=token, digest=digest))

        if info["path"] is not None:
            return FileResponse(info["path"],
                                media_type="application/octet-stream")

        size = info["size"]
        model_id = info["id"]

        async def slices():
            offset = 0
            while offset < size:
                chunk = await query(
                    request,
                    lambda cur: dispatch_api.model_chunk(
                        cur, model_id=model_id, offset=offset,
                        length=MODEL_CHUNK_BYTES))
                if not chunk:
                    return
                offset += len(chunk)
                yield chunk

        return StreamingResponse(
            slices(), media_type="application/octet-stream",
            headers={"Content-Length": str(size)})

    @app.post("/api/sandbox/ready")
    async def sandbox_ready(request: Request):
        """The driver has the dispatch's models; start the wall clock here.

        The new dispatch moment travels **in the body**. `Date` is this
        protocol's channel for the claim moment and the middleware below
        rewrites it from a request-scope value; giving the same header a second
        meaning on a second endpoint is the mistake `docs/模型就绪预取.md`
        records as rejected.
        """
        token = bearer(request)
        payload = await body_of(request)()
        def work(cur):
            return dispatch_api.ready(
                cur, token=token, body=payload, now=clock.now(),
                grace_seconds=cfg.key_grace_seconds,
            )
        moment = await query(request, work)
        if moment == "expired":
            return JSONResponse(
                status_code=409, content={"error": {"code": "key_expired"}}
            )
        return {"ok": True, "startedAt": moment}

    @app.post("/api/sandbox/result")
    async def sandbox_result(request: Request):
        token = bearer(request)
        payload = await body_of(request)()
        def work(cur):
            return dispatch_api.result(
                cur, token=token, body=payload, now=clock.now()
            )
        status = await query(request, work)
        if status == "expired":
            return JSONResponse(
                status_code=409, content={"error": {"code": "key_expired"}}
            )
        if status == "unusable":
            # The record is settled as a failed evaluation (dispatch recorded
            # why), so this is a *successful* answer to the sandbox: 200 tells
            # it to stop retrying a payload that will never become valid.
            #
            # Answering 5xx here was the bug: the sandbox retries five times,
            # then drops it, and the reclaim timer hands the same judge the
            # same record -- an endless loop with a 500 per lap and no verdict
            # anyone could act on. See `UnusableOutcome`.
            return {"ok": True, "accepted": False,
                    "note": "outcome did not satisfy the platform contract; "
                            "the game was settled as a failed evaluation"}
        return {"ok": True}

    @app.get("/api/sandbox/status")
    async def sandbox_status(request: Request):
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
        def work(cur):
            return {"items": dispatch_api.sandbox_status(cur, now=clock.now())}
        return await query(request, work)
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
