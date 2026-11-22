"""Accounts and problems: the endpoints that do not depend on a game type.

Register, log in, log out, who am I; list problems, read one, fetch its
resources. None of these touch `records` or any versus table.
"""

from __future__ import annotations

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


def list_problems(cur, *, now: str, is_ended=None) -> dict:
    """Every problem with its phase.

    `is_ended` is the problem type's predicate -- see `_status`. The api layer
    passes versus's; core has no opinion on what "ended" means.
    """
    cur.execute(
        "SELECT id, title, starts_at, ends_at FROM problems ORDER BY id"
    )
    items = []
    for problem_id, title, starts_at, ends_at in cur.fetchall():
        items.append(
            {
                "id": problem_id,
                "title": title,
                "status": _status(cur, problem_id, starts_at, now, is_ended),
                "startsAt": starts_at,
                "endsAt": ends_at,
            }
        )
    return {"items": items}


def get_problem(cur, *, problem_id: str, now: str, is_ended=None) -> dict:
    """The problem itself. The caller adds `mySubmission` / `myMatch`.

    Those two are versus knowledge, so they are composed in api/app.py rather
    than here -- core must not import versus (docs/server-模块划分.md §五).
    """
    cur.execute(
        "SELECT title, statement_path, starts_at, ends_at FROM problems WHERE id=?",
        (problem_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise ApiError(404, "problem_not_found", "题目不存在")
    title, statement_path, starts_at, ends_at = row

    try:
        media = packs.load_pack(f"{_problems_dir}/{problem_id}").files()
    except packs.LoadError as exc:
        raise ApiError(500, "internal_error", f"题目文件不可读: {exc}") from exc

    return {
        "id": problem_id,
        "title": title,
        "status": _status(cur, problem_id, starts_at, now, is_ended),
        "startsAt": starts_at,
        "endsAt": ends_at,
        "statement": media.get(statement_path, ""),
    }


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


def _status(cur, problem_id: str, starts_at: str, now: str,
            is_ended=None) -> str:
    """`upcoming` / `ongoing` / `ended`.

    "ended" is the problem type's answer -- for versus it means a frozen ladder
    exists, which core cannot see. The caller passes `is_ended`; without one the
    problem is never reported as ended, which is the correct fallback for a type
    that has no end state of its own.
    """
    if is_ended is not None and is_ended(cur, problem_id):
        return "ended"
    return "upcoming" if now < starts_at else "ongoing"
