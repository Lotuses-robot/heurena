"""The one error shape every endpoint returns.

The api layer raises `ApiError`; a handler in app.py turns it into

    {"error": {"code": ..., "message": ...}}

with the status code. `code` is what callers branch on and must stay stable;
`message` is for humans and may change.
"""


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class UnusableOutcome(Exception):
    """A judge answered, and its answer does not satisfy the platform's contract.

    **Deliberately not an `ApiError`.** An `ApiError` becomes a 4xx/5xx and the
    transaction rolls back, which would undo `records.finish` and leave the
    record `dispatched` -- the sandbox retries, the reclaim timer re-dispatches
    the same judge, and the loop never ends (measured 2026-11-25: an outcome
    missing `reason` stranded the record forever).

    Raised by a problem type's handler, caught by `dispatch.api.result`, which
    settles the record as a *failed evaluation* instead. That is the truth --
    the judge ran and produced nothing usable -- and it is the one shape
    `versus.advance._failure_streak` counts, so three in a row abort the match
    instead of spinning.

    Defined in `core` so `dispatch` can catch it without importing a problem
    type (docs/server-模块划分.md §五).
    """
