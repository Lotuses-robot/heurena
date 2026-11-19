"""The only place that reads the wall clock.

Taking `now` from a function makes every timestamped test able to pass an
explicit value instead of sleeping, and makes "what time was it when this code
ran" a question with one answer.
"""

from datetime import datetime, timezone


FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def plus(now: str, *, seconds: float = 0, days: int = 0) -> str:
    """`now` shifted, in the same format.

    One place for the arithmetic: the format string was previously repeated in
    four modules, which is four places to get the timezone wrong.
    """
    from datetime import timedelta

    return (parse(now) + timedelta(seconds=seconds, days=days)).strftime(FORMAT)


def parse(moment: str):
    """ISO-8601 UTC -> aware datetime."""
    from datetime import datetime, timezone

    return datetime.strptime(moment, FORMAT).replace(tzinfo=timezone.utc)


def now() -> str:
    """ISO-8601 UTC, second resolution, e.g. 2026-11-19T10:00:00Z.

    The database stores this format and compares it as a string, which works
    because the format sorts lexicographically in time order.
    """
    return datetime.now(timezone.utc).strftime(FORMAT)
