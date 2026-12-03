"""Turn an engineering record's stored `files` into the `/work` players block.

The record stores a **reference**, not the code: `{"main.py": {"submissionId":
42}}`. This reads the code back and hands the driver what its contract wants:

    {"a": {"source": ..., "language": "cpp", "modelId": None}}

`main.<ext>`, not `player_a.<ext>`: engineering has one player and no sides,
so naming its file after a side would carry versus's vocabulary into a type
that has no opponents. The result still uses side `a`, because that is what the
driver's single-player contract calls it -- and `players` requires a key.

**This is X11's seam.** `dispatch.api.work` is handed a resolver per problem
type, so a record written by one type is never read by another's rules. The
versus resolver reads `submissions`; this one reads `engineering_submissions`;
neither can see the other's programs. A single global resolver (the bug X11
names) would let an engineering record resolve to a versus submission id, which
is reading somebody else's code.
"""

from __future__ import annotations

#: The one filename prefix engineering recognises. Unlike versus, there is no
#: per-side table: every engineering record has exactly one file, always `main`.
MAIN_STEM = "main"

#: The file the server writes beside the judge, carrying this evaluation's
#: seed.
#:
#: **The player does not get it by default.** A submission should read its
#: input from standard input -- that is the shape every AHC problem has, and
#: the shape `close_stdin` exists to make possible. Handing the seed file to
#: the player taught the wrong thing: a program written against it has to be
#: rewritten for any real contest, and the statement had to explain a filename
#: no other platform has.
#:
#: A pack that *wants* the old arrangement can still have it, by naming this
#: file in the player's `resources` through its own resolver -- but the
#: reference pack no longer does, and neither should a new one.
SEED_FILE = "heurena.json"

#: Suffix -> language, the inverse of `judge.SUFFIX`. Imported rather than
#: written twice so a language added to the write side cannot be unrecognised
#: here -- the record would then dispatch with no player at all.
def _language_by_suffix() -> dict[str, str]:
    from heurena_server.engineering import judge

    return {suffix.lstrip("."): language
            for language, suffix in judge.SUFFIX.items()}


def resolve_files(cur, files: dict) -> dict:
    """`{"main.py": {"submissionId": 42}}` -> `{"a": {source, language, modelId}}`.

    A record that stores literal source instead of a reference is passed
    through with its language from the filename -- the same tolerance versus's
    resolver has, so a hand-written test record and a real one take one code
    path.

    `modelId` is always `None`: engineering has no model channel (X10). The key
    is present so `dispatch.work` pops the same name for both types and builds
    `modelRef` uniformly; the driver then gets `null`, which its contract
    allows.
    """
    languages = _language_by_suffix()
    players: dict[str, dict] = {}
    for name, value in files.items():
        stem, _dot, suffix = name.partition(".")
        if stem != MAIN_STEM:
            # Not an engineering file. Skipping rather than inventing a side
            # is the same rule versus applies to an unrecognised name: a
            # player's code has exactly one entry point (the Z1 lesson).
            continue
        language = languages.get(suffix)
        if language is None:
            continue
        if isinstance(value, dict) and "submissionId" in value:
            source = _code_of(cur, value["submissionId"])
        else:
            source = value
        players["a"] = {
            "source": source,
            "language": language,
            "modelId": None,
            # **No `resources`.** The player's input arrives on stdin, and the
            # seed file stays the judge's alone. An earlier version declared
            # `SEED_FILE` here so the player could open it; that made the
            # reference pack teach a filename no other platform has. A pack
            # that really wants a data file can declare it in `pack.resources`
            # -- that is what resources are for -- but the seed is not one.
        }
        # One player, so the first (only) file is the whole answer.
        break
    return players


def _code_of(cur, submission_id: int) -> str:
    """The source of one engineering submission.

    A missing row means the record points at a submission that does not exist,
    which cannot happen through the write path (the id came from the same
    transaction) but can after a hand edit. Raising is right: dispatching an
    empty player would run a program that is not the one the score would be
    attributed to.
    """
    cur.execute(
        "SELECT code FROM engineering_submissions WHERE id=?", (submission_id,))
    row = cur.fetchone()
    if row is None:
        raise KeyError(
            f"engineering record refers to submission {submission_id},"
            f" which does not exist")
    return row[0]
