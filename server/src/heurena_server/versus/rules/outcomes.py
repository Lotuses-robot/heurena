"""What a judge may send back, and what it means.

The platform understands exactly one thing about a judge's answer: the `result`
field and its five legal values (L38). Everything else belongs to the game and
is stored without being looked at.

`violator_of` is expressed in user ids rather than a/b so callers do not repeat
the mapping -- that mapping is where an opponent gets frozen by accident.
"""

from __future__ import annotations

import json

MAX_BYTES = 1024 * 1024  # S51

RESULTS = ("a_win", "b_win", "draw", "a_violation", "b_violation")
VIOLATIONS = ("a_violation", "b_violation")


class OutcomeError(ValueError):
    """The judge's answer does not satisfy the platform's contract."""


def parse_outcome(raw: object) -> tuple[dict, str]:
    """Validate a judge's answer and return (outcome, verdict).

    `raw` is the decoded `finish` payload. It must be a JSON object carrying a
    `result` field from RESULTS, and must serialise to at most MAX_BYTES.

    The error message names the problem and is meant to become the
    `error.detail` reported back to the sandbox, so it must not dump the whole
    payload.
    """
    if not isinstance(raw, dict):
        raise OutcomeError(f"outcome must be an object, got {type(raw).__name__}")

    if "result" not in raw:
        raise OutcomeError("outcome has no 'result' field")

    verdict = raw["result"]
    if not isinstance(verdict, str):
        raise OutcomeError(f"'result' must be a string, got {type(verdict).__name__}")
    if verdict not in RESULTS:
        raise OutcomeError(
            f"'result' is {verdict!r}; must be one of {', '.join(RESULTS)}"
        )

    size = len(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
    if size > MAX_BYTES:
        raise OutcomeError(f"outcome is {size} bytes; the limit is {MAX_BYTES}")

    return raw, verdict


def violator_of(verdict: str, player_a: int, player_b: int) -> int | None:
    """Which user the verdict blames, or None for a normal result."""
    if verdict == "a_violation":
        return player_a
    if verdict == "b_violation":
        return player_b
    return None


def is_violation(verdict: str) -> bool:
    """Whether this verdict voids the game and blames someone (L24)."""
    return verdict in VIOLATIONS


def counts_toward_match(verdict: str) -> bool:
    """Whether this game advances the match's effective-game count (L26).

    This is the Python half of the rule. `EFFECTIVE_GAME_SQL` is the SQL half;
    both read VIOLATIONS, so adding a non-counting verdict changes one place.
    """
    return verdict not in VIOLATIONS


def effective_game_sql(verdict_column: str = "verdict") -> str:
    """The same rule as `counts_toward_match`, for a WHERE clause.

    Five queries need "a finished game that counted". Spelling the verdict list
    out at each of them meant five edits for every new verdict; this is one.
    """
    quoted = ", ".join(f"'{v}'" for v in VIOLATIONS)
    return f"{verdict_column} NOT IN ({quoted})"