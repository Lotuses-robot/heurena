"""What a judge may send back, and what it means.

The platform understands exactly one thing about a judge's answer: the `result`
field and its five legal values (L38). Everything else belongs to the game and
is stored without being looked at.

`violator_of` is expressed in user ids rather than a/b so callers do not repeat
the mapping -- that mapping is where an opponent gets frozen by accident.
"""

from __future__ import annotations

import json

from heurena_server.core.errors import UnusableOutcome

MAX_BYTES = 1024 * 1024  # S51

RESULTS = ("a_win", "b_win", "draw", "a_violation", "b_violation")

#: The per-side label lists a judge must supply (L61).
#:
#: `aTags` describes the player on side **a**, `bTags` the one on side b. The
#: platform credits each list to the user on that side and counts the phrases;
#: it never interprets them. A pack writes whole facts -- `"black win"`,
#: `"white lose"` -- so a spectator can read one string and know the story,
#: and the histogram needs no second lookup to be meaningful.
#:
#: Required, like `reason`: a pack that omits them would leave its players
#: with silently empty tag statistics, and nothing downstream could tell that
#: apart from "this pack has no tags".
TAGS_FIELDS = ("aTags", "bTags")
VIOLATIONS = ("a_violation", "b_violation")


class OutcomeError(UnusableOutcome, ValueError):
    """The judge's answer does not satisfy the platform's contract.

    **Both bases, and each one is load-bearing.**

    `ValueError` is what this has always been, and every existing test and
    caller catches it by that name.

    `UnusableOutcome` is what makes the failure *survivable*: `dispatch.api`
    catches it and settles the record as a failed evaluation, so the match
    advances to its next game (or aborts after three) instead of the record
    being stranded in `dispatched` forever. Before this base existed, a judge
    that omitted `reason` reliably wedged its match.
    """


def parse_outcome(raw: object) -> tuple[dict, str]:
    """Validate a judge's answer and return (outcome, verdict).

    `raw` is the decoded `finish` payload. It must be a JSON object carrying
    a `result` field from RESULTS **and a `reason` string**, and must
    serialise to at most MAX_BYTES.

    **`reason` is required (L60).** It is the only field a pack chooses that
    the platform can count across packs: `result` says who won, `reason` says
    how, and a histogram of "how" is what tells an organiser whether games
    end by play or by crashes. Leaving it optional would make that histogram
    silently incomplete for whichever pack forgot it, which is worse than
    refusing the outcome.

    The value is still the pack's own vocabulary -- `five_in_a_row` and
    `reversed:foul` are both legal. The platform counts them, it does not
    interpret them.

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

    reason = raw.get("reason")
    if not isinstance(reason, str):
        raise OutcomeError(
            f"outcome has no 'reason' string, got {type(reason).__name__}"
        )

    for field in TAGS_FIELDS:
        tags = raw.get(field)
        if not isinstance(tags, list):
            raise OutcomeError(
                f"outcome has no '{field}' array, got {type(tags).__name__}"
            )
        for tag in tags:
            if not isinstance(tag, str) or not tag:
                raise OutcomeError(
                    f"'{field}' must hold non-empty strings, got {tag!r}"
                )

    size = len(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
    if size > MAX_BYTES:
        raise OutcomeError(f"outcome is {size} bytes; the limit is {MAX_BYTES}")

    return raw, verdict


def is_evaluation_failed(raw: object) -> bool:
    """Whether the judge marked this outcome as an evaluation failure.

    Such a game has no verdict: `versus_records.outcome` stays NULL, no rating
    moves, no submission freezes, and the failure streak counts it.
    """
    if not isinstance(raw, dict):
        return False
    return bool(raw.get("evaluationFailed"))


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