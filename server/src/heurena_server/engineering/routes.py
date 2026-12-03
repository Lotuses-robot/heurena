"""Engineering's HTTP surface, registered as one unit (X12).

Eight endpoints, contract §一. Five of them are engineering-only paths that
versus does not register (`submissions`, `submission/{sid}` under a track,
`submission/{sid}/case/{index}/data`, `ladder/final`, `systemtest`). **Three
share a path with versus**, verbatim:
`GET/PUT .../tracks/{track}/mysubmission` and `GET .../tracks/{track}/ladder`.
That is a real collision, not a mistake in this file: contract §一 and versus's
own routes both use `/api/problem/{id}/tracks/{track}/...`, and FastAPI matches
the **first registered** route for a path.

So this module registers the shared paths with a **kind dispatcher**: it reads
`problems.kind` and calls versus's API for a versus problem, engineering's for
an engineering one. `api/app.py` registers this module **before**
`versus_routes.register`, so the dispatcher is the one that matches; versus's
own handlers for those three paths are then unreachable and can be deleted
from its side whenever that line is next open. Doing it here rather than there
keeps the versus package free of engineering, which is the direction the module
split (`docs/server-模块划分.md` §五) allows -- engineering may see versus, the
reverse is not true.

The shared handlers are thin on purpose. The only real work the versus branch
does beyond calling `versus_api` is multipart parsing for the PUT, which is
copied from `versus/routes.py` because reaching into a closure to reuse it is
worse than a second copy of a request parser. It is marked `_versus_` and
points at the original.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from heurena_server.core import errors
from heurena_server.engineering import api as engineering_api
from heurena_server.engineering import store as engineering_store
from heurena_server.versus import advance as versus_advance
from heurena_server.versus import api as versus_api
from heurena_server.versus import store as versus_store

#: How big a code-only submission body may be, before the form is even parsed.
#: The model allowance versus adds is absent: engineering refuses a model, so a
#: body larger than the code cap can only be an attack or a mistake.
_FORM_FRAMING_BYTES = 1024 * 1024


def register(app: FastAPI, *, cfg, clock, query, require_user, current_user,
             body_of, require_json, models_dir_of) -> None:
    """Register every engineering route on `app`.

    The plumbing arrives as parameters for the same reason versus's does: each
    is a closure over `create_app`'s state, and importing or re-deriving one
    would be a second truth.
    """

    # ── shared-path dispatcher ───────────────────────────────────────────────

    def kind_of(cur, problem_id: str) -> str | None:
        """The problem's kind, or None when there is no such problem."""
        cur.execute("SELECT kind FROM problems WHERE id=?", (problem_id,))
        row = cur.fetchone()
        return None if row is None else row[0]

    def _versus_nudge(cur, now: str) -> None:
        """The queue may have moved -- same call versus's PUT makes."""
        versus_advance.push_queue(
            cur, now=now, gate=cfg.max_running_per_problem)

    @app.get("/api/problem/{problem_id}/tracks/{track}/mysubmission")
    async def get_mysubmission(problem_id: str, track: str, request: Request):
        """My current submission, whichever type the problem is."""
        user_id = await require_user(request)

        def work(cur):
            if kind_of(cur, problem_id) == "engineering":
                return engineering_api.get_my_submission(
                    cur, user_id=user_id, problem_id=problem_id, track=track)
            return versus_api.get_submission(
                cur, user_id=user_id, problem_id=problem_id, track=track)

        return await query(request, work)

    @app.put("/api/problem/{problem_id}/tracks/{track}/mysubmission")
    async def put_mysubmission(problem_id: str, track: str, request: Request):
        """Store a submission. Engineering refuses `model`; versus accepts it.

        The content type decides how the body is read, not the kind: a
        multipart body is parsed the same way for both, and only the
        engineering branch rejects the model part.

        **The status code is decided here, not on the decorator.** Engineering's
        contract fixes 201 on a successful submit (§三); versus's route answers
        200. One route serves both, so it returns an explicit `JSONResponse`
        with the code its kind's contract names. A decorator-level
        `status_code=201` would have changed versus's answer too.
        """
        user_id = await require_user(request)
        ctype = request.headers.get("content-type", "")
        now = clock.now()

        collected: list = []
        if ctype.startswith("multipart/form-data"):
            code, language, model = await _multipart_submission(request, cfg)
        else:
            require_json(request)
            payload = await body_of(request)()
            code = payload.get("code")
            language = payload.get("language")
            model = None

        created = {"engineering": False}

        def work(cur):
            if kind_of(cur, problem_id) == "engineering":
                created["engineering"] = True
                return engineering_api.submit(
                    cur, user_id=user_id, problem_id=problem_id, track=track,
                    code=code, language=language, now=now,
                    max_bytes=cfg.code_max_bytes,
                    has_model=model is not None,
                )
            result = versus_api.put_submission(
                cur, user_id=user_id, problem_id=problem_id, track=track,
                code=code, language=language, now=now,
                max_bytes=cfg.code_max_bytes, model=model,
                collected=collected,
            )
            if result["modelHash"] is not None:
                versus_store.write_model_file(
                    models_dir_of(),
                    digest=result["modelHash"], content=model)
            _versus_nudge(cur, now)
            return result

        try:
            try:
                result = await query(request, work)
            except errors.ApiError as exc:
                # The one error the contract gives extra fields (§三 ①):
                # `evaluation_in_progress` carries the running submission's id
                # and progress so a client can show it. `ApiError` keeps its
                # one code/message shape; the numbers ride on `extra`, which
                # only this route reads.
                extra = getattr(exc, "extra", None)
                if extra:
                    body = {"error": {"code": exc.code,
                                      "message": exc.message, **extra}}
                    return JSONResponse(status_code=exc.status, content=body)
                raise
        finally:
            if collected:
                versus_api.collect_model_files(models_dir_of(), collected)
        if created["engineering"]:
            return JSONResponse(content=result, status_code=201)
        return result

    @app.get("/api/problem/{problem_id}/tracks/{track}/ladder")
    async def ladder_route(problem_id: str, track: str, request: Request):
        """The live board, whichever type the problem is."""
        user_id = await current_user(request)

        def work(cur):
            if kind_of(cur, problem_id) == "engineering":
                return engineering_api.ladder(
                    cur, user_id=user_id, problem_id=problem_id, track=track)
            return versus_api.ladder(
                cur, problem_id=problem_id, track=track, user_id=user_id)

        return await query(request, work)

    # ── engineering-only paths ───────────────────────────────────────────────

    @app.get("/api/problem/{problem_id}/tracks/{track}/submissions")
    async def list_submissions(problem_id: str, track: str, request: Request):
        """My submission history. **Engineering only** -- versus keeps one row."""
        user_id = await require_user(request)

        def work(cur):
            return engineering_api.list_submissions(
                cur, user_id=user_id, problem_id=problem_id, track=track)

        return await query(request, work)

    @app.get("/api/problem/{problem_id}/tracks/{track}/submission/{sid}")
    async def submission_detail(problem_id: str, track: str, sid: int,
                                request: Request):
        """One submission. Per-case detail and compiler output: author only."""
        viewer_id = await current_user(request)

        def work(cur):
            return engineering_api.get_submission(
                cur, viewer_id=viewer_id, problem_id=problem_id, track=track,
                sid=sid)

        return await query(request, work)

    @app.get(
        "/api/problem/{problem_id}/tracks/{track}/submission/{sid}"
        "/case/{case_index}/data")
    async def case_data(problem_id: str, track: str, sid: int,
                        case_index: int, request: Request,
                        phase: str = engineering_store.PHASE_CONTEST):
        """One case's judge `data`, for the renderer. **Engineering only.**

        The path is more specific than `submission/{sid}` so FastAPI's
        first-match rule cannot swallow it, but it is registered after that
        route anyway and the two shapes do not overlap.

        `phase` is a query parameter with `contest` as the default. An unknown
        value is a 400 here rather than an empty result downstream: a typo like
        `test` would otherwise read as "this case has no data", which is the
        same body as a real absence.
        """
        viewer_id = await require_user(request)
        if phase not in (engineering_store.PHASE_CONTEST,
                         engineering_store.PHASE_SYSTEM):
            raise errors.ApiError(
                400, "bad_request",
                "phase 只能是 contest 或 system")

        def work(cur):
            return engineering_api.get_case_data(
                cur, viewer_id=viewer_id, problem_id=problem_id, track=track,
                sid=sid, case_index=case_index, phase=phase)

        return await query(request, work)

    @app.get("/api/problem/{problem_id}/tracks/{track}/ladder/final")
    async def final_ladder(problem_id: str, track: str, request: Request):
        """The final board. **Engineering only** -- versus freezes into its
        live ladder instead, so it has no second endpoint."""
        user_id = await current_user(request)

        def work(cur):
            return engineering_api.final_ladder(
                cur, user_id=user_id, problem_id=problem_id, track=track)

        return await query(request, work)

    @app.get("/api/problem/{problem_id}/tracks/{track}/systemtest")
    async def systemtest(problem_id: str, track: str, request: Request):
        """System-test progress. **Engineering only** -- versus has no re-run."""
        def work(cur):
            return engineering_api.system_test_status(
                cur, problem_id=problem_id, track=track)

        return await query(request, work)

    # ── helpers ──────────────────────────────────────────────────────────────

    async def _multipart_submission(request: Request, cfg):
        """Read `code` / `language` / `model` from a multipart body.

        A copy of `versus/routes.py`'s parser, size cap included, because that
        one is a closure and reaching into it would mean exposing versus's
        internals to this package. The engineering branch refuses the model
        downstream (`model_not_supported`); reading it here is what lets the
        versus branch, on the same path, still accept it.

        The cap is the code allowance plus a model's plus framing. A
        code-only client never reaches the model's share, so the cap does not
        reject a correct engineering request.
        """
        declared = request.headers.get("content-length")
        limit = cfg.code_max_bytes + versus_store.MODEL_MAX_BYTES + _FORM_FRAMING_BYTES
        if declared is not None:
            try:
                if int(declared) > limit:
                    raise errors.ApiError(
                        413, "request_too_large",
                        f"请求体超过 {limit} 字节")
            except ValueError:
                raise errors.ApiError(
                    400, "bad_request", "Content-Length 不是整数") from None

        try:
            form = await request.form(max_files=1, max_fields=8)
        except Exception as exc:                    # noqa: BLE001
            raise errors.ApiError(
                400, "bad_request", f"multipart 解析失败：{exc}") from exc

        try:
            code = form.get("code")
            language = form.get("language")
            upload = form.get("model")
            model = None
            if upload is not None and not isinstance(upload, str):
                model = await upload.read()
                if len(model) > versus_store.MODEL_MAX_BYTES:
                    raise errors.ApiError(
                        413, "model_too_large",
                        f"model.bin 超过 "
                        f"{versus_store.MODEL_MAX_BYTES // (1024 * 1024)} MiB")
            elif isinstance(upload, str):
                raise errors.ApiError(
                    400, "bad_request", "model 必须作为文件上传，不能是文本字段")
        finally:
            await _close_form(form)
        return code, language, model

    async def _close_form(form) -> None:
        close = getattr(form, "close", None)
        if close is not None:
            await close()
