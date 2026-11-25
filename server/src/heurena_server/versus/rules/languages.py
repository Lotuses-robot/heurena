"""Which languages a submission may name.

**The server keeps its own list**, and that is not duplication for its own
sake: the server must not import the sandbox package (a different repository,
and the server runs on a different machine). It has to reject an unknown
language *before* the submission is stored, because a submission the sandbox
cannot run is a match that fails every game it is drawn into.

So there are two lists, and `tests/test_languages.py` compares them. That test
is the only thing keeping them honest, which makes it the most important part
of this module.
"""

from __future__ import annotations

#: Every name here must exist in the sandbox's `heurena_sandbox/languages.py`.
#: Adding a language is: add a row there, add a name here, and the agreement
#: test in `tests/test_languages.py` passes.
SUPPORTED = frozenset({"python", "cpp", "c"})

DEFAULT = "python"


def validate(language: object) -> str:
    """Check a submission's `language` and return it normalised.

    Accepts `None` as "the client did not send one", which is the pre-v9
    contract -- those requests are Python.
    """
    from heurena_server.core.errors import ApiError

    if language is None:
        return DEFAULT
    if not isinstance(language, str):
        raise ApiError(400, "bad_request", "language must be a string")
    if language not in SUPPORTED:
        raise ApiError(
            400, "unknown_language",
            f"不支持的语言：{language}；可选：{', '.join(sorted(SUPPORTED))}")
    return language