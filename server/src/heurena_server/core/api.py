"""Accounts and problems: the endpoints that do not depend on a game type.

Register, log in, log out, who am I; list problems, read one, fetch its
resources. None of these touch `records` or any versus table.
"""

from __future__ import annotations

import json
import re

from heurena_server.core import accounts, clock, packs
from heurena_server.core.errors import ApiError

USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,31}$")

#: Set by api/app.py so this module can read pack files without knowing where
#: the problems directory is.
_problems_dir = "/"


def configure(*, problems_dir: str) -> None:
    global _problems_dir
    _problems_dir = problems_dir


# ── auth ─────────────────────────────────────────────────────────────────────


def register(
    cur, *, invite: object, username: object, password: object, now: str,
    min_password: int,
) -> dict:
    if not isinstance(invite, str) or not isinstance(username, str) or not isinstance(
        password, str
    ):
        raise ApiError(400, "bad_request", "invite, username and password are required")

    if not USERNAME.match(username):
        raise ApiError(
            400, "username_invalid",
            "用户名须以字母开头，只含字母数字下划线，不超过 32 字符",
        )
    if len(password) < min_password:
        raise ApiError(400, "password_too_short", f"密码至少 {min_password} 个字符")

    cur.execute("SELECT used_by FROM invites WHERE code=?", (invite,))
    row = cur.fetchone()
    if row is None:
        raise ApiError(400, "invite_invalid", "邀请码不存在")
    if row[0] is not None:
        raise ApiError(400, "invite_invalid", "邀请码已被使用")

    cur.execute("SELECT 1 FROM users WHERE username=?", (username,))
    if cur.fetchone() is not None:
        raise ApiError(400, "username_taken", "用户名已被占用")

    cur.execute(
        "INSERT INTO users (username,password_hash,created_at) VALUES (?,?,?)",
        (username, accounts.hash_password(password), now),
    )
    user_id = cur.lastrowid
    cur.execute("UPDATE invites SET used_by=?, used_at=? WHERE code=?", (user_id, now, invite))

    return {"id": user_id, "username": username, "isAdmin": False}


def login(cur, *, username: object, password: object, now: str) -> tuple[dict, str]:
    """Returns (user, token). The token is what the cookie carries."""
    if not isinstance(username, str) or not isinstance(password, str):
        raise ApiError(401, "invalid_credentials", "用户名或密码不正确")

    cur.execute(
        "SELECT id, username, password_hash, is_admin FROM users WHERE username=?",
        (username,),
    )
    row = cur.fetchone()
    if row is None or not accounts.verify_password(password, row[2]):
        # Same error either way: saying "no such user" would reveal who exists.
        raise ApiError(401, "invalid_credentials", "用户名或密码不正确")

    user_id, name, _, is_admin = row
    token = accounts.issue_token()
    cur.execute(
        "INSERT INTO sessions (token_hash,user_id,created_at,last_seen_at,expires_at)"
        " VALUES (?,?,?,?,?)",
        (accounts.hash_token(token), user_id, now, now,
         clock.plus(now, days=30)),
    )
    return {"id": user_id, "username": name, "isAdmin": bool(is_admin)}, token


def logout(cur, *, token: str | None) -> None:
    if not token:
        return
    cur.execute("DELETE FROM sessions WHERE token_hash=?", (accounts.hash_token(token),))


def me(cur, *, token: str | None, now: str) -> dict:
    if not token:
        return {"user": None}
    user_id = accounts.session_user(cur, token, now=now)
    if user_id is None:
        return {"user": None}
    cur.execute("SELECT username, is_admin FROM users WHERE id=?", (user_id,))
    name, is_admin = cur.fetchone()
    return {"user": {"id": user_id, "username": name, "isAdmin": bool(is_admin)}}


# ── problems ─────────────────────────────────────────────────────────────────


def list_problems(cur, *, now: str, tracks_of=None) -> dict:
    """Every problem with its phase and the tracks it declares.

    `tracks_of` is the problem type's predicate for "has this track ended" --
    see `_status`. Tracks themselves carry no status: a track is a declaration
    (id, name, rule), and the one track-level fact that exists -- whether its
    ladder is still live -- is answered by that track's ladder endpoint. A
    second copy here would be the same fact maintained twice.
    """
    cur.execute(
        "SELECT id, title, kind, starts_at, ends_at, tracks"
        " FROM problems ORDER BY id"
    )
    items = []
    for (problem_id, title, kind, starts_at, ends_at,
         tracks_json) in cur.fetchall():
        statuses = _ended_by_track(cur, problem_id, tracks_json, tracks_of)
        items.append(
            {
                "id": problem_id,
                "kind": kind,
                "title": title,
                "status": _summarise(statuses, starts_at, now),
                "startsAt": starts_at,
                "endsAt": ends_at,
                "tracks": _declared_tracks(tracks_json),
            }
        )
    return {"items": items}


def get_problem(cur, *, problem_id: str, now: str, tracks_of=None) -> dict:
    """The problem itself. The caller adds the per-track "mine" fields.

    Those are versus knowledge, so they are composed in api/app.py rather than
    here -- core must not import versus (docs/server-模块划分.md §五).
    """
    cur.execute(
        "SELECT title, kind, statement_path, starts_at, ends_at, tracks"
        " FROM problems WHERE id=?",
        (problem_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise ApiError(404, "problem_not_found", "题目不存在")
    title, kind, statement_path, starts_at, ends_at, tracks_json = row

    try:
        media = packs.load_pack(f"{_problems_dir}/{problem_id}").files()
    except packs.LoadError as exc:
        raise ApiError(500, "internal_error", f"题目文件不可读: {exc}") from exc

    statuses = _ended_by_track(cur, problem_id, tracks_json, tracks_of)
    return {
        "id": problem_id,
        "kind": kind,
        "title": title,
        "status": _summarise(statuses, starts_at, now),
        "startsAt": starts_at,
        "endsAt": ends_at,
        "tracks": _declared_tracks(tracks_json),
        "statement": media.get(statement_path, ""),
    }


def _declared_tracks(tracks_json: str) -> list[dict]:
    """The track list stored on the problem, as the pack declared it.

    Falls back to the default track rather than raising: this value is written
    by the loader from a validated pack, but L31 permits editing the database
    directly, and one malformed row must not make the whole problem list 500.
    """
    try:
        value = json.loads(tracks_json)
        tracks = [
            {**item, "id": item["id"]}
            for item in value
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ]
        return tracks or [dict(packs.DEFAULT_TRACKS[0])]
    except (TypeError, ValueError, KeyError):
        return [dict(packs.DEFAULT_TRACKS[0])]


def _ended_by_track(cur, problem_id: str, tracks_json: str,
                    tracks_of=None) -> list[bool]:
    """Whether each declared track has a frozen ladder.

    Not exposed: this exists only so `_summarise` can answer for the problem as
    a whole. A caller wanting a track's phase asks that track's ladder, which
    is the one place the answer is maintained.
    """
    return [
        bool(tracks_of(cur, problem_id, track["id"])) if tracks_of else False
        for track in _declared_tracks(tracks_json)
    ]


def _summarise(ended: list[bool], starts_at: str, now: str) -> str:
    """All tracks ended -> ended; nothing started -> upcoming; else ongoing."""
    if ended and all(ended):
        return "ended"
    if now < starts_at:
        return "upcoming"
    return "ongoing"


def get_resources(cur, *, problem_id: str) -> dict:
    """The resource files' names and sizes. **Not their content.**

    Clicking a file in the UI is what fetches it, from
    `get_resource` below. Splitting them keeps this response small whatever
    the pack contains, and means a client lists a file it never opens without
    paying for its bytes.

    The judge and the statement are not resources even though they sit in the
    same directory: `meta.json` names what is shared, and that is the list.
    """
    pack = _pack_of(cur, problem_id)
    media = pack.files()
    return {
        "files": [
            {"name": name, "sizeBytes": len(media[name].encode("utf-8"))}
            for name in pack.resources if name in media
        ]
    }


def get_view(cur, *, problem_id: str) -> dict:
    """The pack's renderer, as source text.

    Separate from `get_resource` on purpose. A resource is a file the pack
    offers to *people* -- a template, a rule module. The view is a file the
    *frontend* loads and runs, and it is declared on its own in `meta.json`
    (L57), so it is fetched from its own path.

    A pack without one is not an error the caller caused: it just has no
    renderer, and the frontend falls back to showing the raw `data`.
    """
    pack = _pack_of(cur, problem_id)
    if pack.view is None:
        raise ApiError(404, "no_view", "这道题没有提供渲染脚本")
    media = pack.files()
    if pack.view not in media:
        raise ApiError(404, "no_view", "渲染脚本不存在")
    return {"name": pack.view, "content": media[pack.view]}


def get_resource(cur, *, problem_id: str, name: str) -> dict:
    """One resource file, with its content.

    **The name is checked against the pack's declared resources**, not joined
    onto a path. That is what keeps `judge.py` -- which lives in the same
    directory -- unreachable through this endpoint, and what makes traversal
    attempts a plain 404 instead of a filesystem question.
    """
    pack = _pack_of(cur, problem_id)
    if name not in pack.resources:
        raise ApiError(404, "resource_not_found", "没有这个资源文件")

    media = pack.files()
    if name not in media:
        # Declared in meta.json but absent on disk. Startup would have
        # refused this pack; reaching here means the file disappeared after.
        raise ApiError(404, "resource_not_found", "资源文件不存在")

    content = media[name]
    return {
        "name": name,
        "content": content,
        "sizeBytes": len(content.encode("utf-8")),
    }


def _pack_of(cur, problem_id: str) -> packs.Pack:
    cur.execute("SELECT 1 FROM problems WHERE id=?", (problem_id,))
    if cur.fetchone() is None:
        raise ApiError(404, "problem_not_found", "题目不存在")
    try:
        return packs.load_pack(f"{_problems_dir}/{problem_id}")
    except packs.LoadError as exc:
        raise ApiError(500, "internal_error", f"题目文件不可读: {exc}") from exc


