"""Passwords, login tokens, and the lookup that turns one into a user.

Passwords: scrypt with a random salt per hash, stored as `hex(salt)$hex(hash)`.
The salt is what stops one rainbow table from cracking every account at once.

Tokens: 32 random bytes, stored as their SHA-256. The database never holds a
working credential, so a leaked backup does not log anyone in.

Sessions: a token is valid until `expires_at` inclusive on the future side.
"Expired" and "unknown" are both None here -- the http layer treats both as
"log in again", and distinguishing them would leak whether a token ever existed.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

#: n=2**14, r=8, p=1 -- the Python docs' recommended interactive values.
#: About 20 ms per hash on the target machine, which is the point.
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SALT_BYTES = 16
_HASH_BYTES = 64

TOKEN_BYTES = 32


def hash_password(password: str) -> str:
    """Return `hex(salt)$hex(scrypt(password, salt))`."""
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_HASH_BYTES,
    )
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check. A malformed `stored` reads as "wrong password".

    Malformed values happen: the ledger lets the organiser edit the database
    directly (L12/L31). Raising would turn a typo into a 500 that reveals the
    account exists.
    """
    try:
        salt_hex, digest_hex = stored.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, AttributeError):
        return False
    if len(salt) != _SALT_BYTES or len(expected) != _HASH_BYTES:
        return False
    actual = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_HASH_BYTES,
    )
    return hmac.compare_digest(actual, expected)


def issue_token() -> str:
    """A new opaque login token. The caller stores `hash_token` of it."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    """What goes in `sessions.token_hash`."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_user(cur, token: str, *, now: str) -> int | None:
    """The user id behind a login token, or None if unknown or expired."""
    cur.execute(
        "SELECT user_id FROM sessions WHERE token_hash=? AND expires_at >= ?",
        (hash_token(token), now),
    )
    row = cur.fetchone()
    return row[0] if row else None


def cleanup_sessions(cur, *, now: str) -> int:
    """Delete expired logins. Returns how many."""
    cur.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    return cur.rowcount