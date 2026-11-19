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
