"""Reading a problem pack off disk.

A pack is a directory whose name is the problem id (one less thing that can
disagree with itself). `meta.json` says what is inside; every other file is
shipped to the judge verbatim.

Being unreadable is not fatal. A pack that fails validation is skipped and the
server still starts -- one bad problem should not take the platform down. The
exception is `endsAt` changing for a pack already in the database: L15 says the
end time is written once and never moved, so that is refused loudly.

The fingerprint covers the path of every file as well as its content. Hashing
content alone would make a rename invisible, and a rename is exactly what
breaks a judge that imports a fixed filename.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field

ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

#: Filenames the dispatch layer writes into the judge's directory, on top of
#: whatever the pack ships. A pack file with one of these names would be
#: silently overwritten. `heurena.json` is core's; player filenames belong to
#: the problem type but have to be refused here, because this is the only place
#: that looks at every file in the pack.
#:
#: **The player names are stems, not whole names.** A submission's language
#: decides the suffix (`player_a.py`, `player_a.cpp`), and the set of languages
#: is not fixed here -- it lives in the versus rules and, on the wire, in the
#: filename itself. Matching the stem covers every language without this module
#: having to know what a language is.
RESERVED_NAMES = frozenset({"heurena.json"})
RESERVED_STEMS = frozenset({"player_a", "player_b"})


def _is_reserved(name: str) -> bool:
    """Whether dispatch would overwrite this pack file.

    `player_a.cpp` collides just as surely as `player_a.py` -- dispatch writes
    whichever one the submission's language names -- so the check is on the
    stem.
    """
    if name in RESERVED_NAMES:
        return True
    stem, _dot, _suffix = name.partition(".")
    return stem in RESERVED_STEMS

REQUIRED = (
    "title",
    "kind",
    "statement",
    "judge",
    "startsAt",
    "endsAt",
    "estimatedDurationMs",
    "totalMemoryMb",
)

KNOWN_KINDS = frozenset({"versus"})

#: What a pack without a `tracks` field declares, and the value
#: `migrations/002_tracks.sql` gives every pre-existing problem.
DEFAULT_TRACKS = ({"id": "main", "name": "默认"},)

TRACK_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,15}$")

#: More than this and the problem page stops being readable; more than one and
#: the operator has to think about which contest is which.
MAX_TRACKS = 4


class LoadError(ValueError):
    """The pack cannot be loaded. The caller skips it and logs."""


@dataclass(frozen=True)
class Pack:
    id: str
    title: str
    kind: str
    statement_path: str
    judge_path: str
    starts_at: str
    ends_at: str
    estimated_duration_ms: int
    total_memory_mb: int
    resources: list[str]
    fingerprint: str
    directory: str
    tracks: tuple[dict, ...] = DEFAULT_TRACKS
    #: The tag vocabulary the pack's judge emits, if it declares one.
    #:
    #: Used to zero-fill the statistics so every declared tag is present even
    #: when it has never occurred. Empty means "do not zero-fill": a pack that
    #: has not declared a vocabulary gets exactly what the counts say.
    stats_tags: tuple[str, ...] = ()

    #: Per-language per-player memory the pack accepts, in MB.
    #:
    #: The judge's `LIMITS` states the base (Python) figure; the sandbox raises
    #: a compiled player to its language's ceiling. `--check-pack` cannot see
    #: that adjustment -- it reads only this repo, and the language table lives
    #: in `heurena-sandbox`. So a pack that offers compiled languages declares
    #: the raised figure here and the budget is checked against it.
    #:
    #: Empty means "not declared"; `checkpack` then applies
    #: `DEFAULT_LANGUAGE_MEM_MB`, so an older pack is still checked against the
    #: numbers the sandbox would actually use.
    language_mem_mb: dict[str, int] = field(default_factory=dict)

    #: The pack's own renderer, if it ships one. Served like a resource; the
    #: frontend loads it and calls its `render(data)` with what the judge put
    #: in `outcome.data` (L57). The platform does not interpret it.
    view: str | None = None

    def files(self) -> dict[str, str]:
        """Every pack file except `meta.json`, read verbatim.

        Read fresh each call: a pack directory is small and the alternative is
        a cache whose staleness nobody can predict.
        """
        result = {}
        for name in sorted(os.listdir(self.directory)):
            if name == "meta.json":
                continue
            path = os.path.join(self.directory, name)
            if not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8") as f:
                result[name] = f.read()
        return result


def load_pack(directory: str) -> Pack:
    """Validate one pack directory. Raises LoadError with a useful reason."""
    problem_id = os.path.basename(os.path.normpath(directory))
    if not ID_PATTERN.match(problem_id):
        raise LoadError(f"bad problem id {problem_id!r}: must match {ID_PATTERN.pattern}")

    meta_path = os.path.join(directory, "meta.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raise LoadError("meta.json is missing") from None
    except json.JSONDecodeError as exc:
        raise LoadError(f"meta.json is not valid JSON: {exc}") from None

    missing = [field for field in REQUIRED if field not in raw]
    if missing:
        raise LoadError(f"meta.json is missing {', '.join(missing)}")

    kind = raw["kind"]
    if kind not in KNOWN_KINDS:
        raise LoadError(
            f"unsupported kind {kind!r}; known kinds: {', '.join(sorted(KNOWN_KINDS))}"
        )

    for field in ("statement", "judge"):
        _check_filename(field, raw[field])

    resources = raw.get("resources", [])
    if not isinstance(resources, list):
        raise LoadError(f"resources must be a list, got {type(resources).__name__}")
    for name in resources:
        _check_filename("resources", name)

    stats_tags = raw.get("statsTags", [])
    if not isinstance(stats_tags, list) or not all(
            isinstance(t, str) and t for t in stats_tags):
        raise LoadError("statsTags must be a list of non-empty strings")

    view = raw.get("view")
    if view is not None:
        _check_filename("view", view)

    if raw["endsAt"] <= raw["startsAt"]:
        raise LoadError("endsAt must be after startsAt")

    for field in ("estimatedDurationMs", "totalMemoryMb"):
        value = raw[field]
        if not isinstance(value, int) or value <= 0:
            raise LoadError(f"{field} must be a positive integer, got {value!r}")

    language_mem_mb = _language_mem_mb(raw.get("languageMemMb"))

    for field in ("statement", "judge"):
        path = os.path.join(directory, raw[field])
        if not os.path.isfile(path):
            raise LoadError(f"{field} file not found: {raw[field]}")

    for name in raw.get("resources", []):
        if not os.path.isfile(os.path.join(directory, name)):
            raise LoadError(f"resource file not found: {name}")

    if view is not None and not os.path.isfile(os.path.join(directory, view)):
        raise LoadError(f"view file not found: {view}")

    for name in os.listdir(directory):
        if _is_reserved(name):
            raise LoadError(f"reserved filename in pack: {name}")

    _check_all_files_readable(directory)

    return Pack(
        id=problem_id,
        title=raw["title"],
        kind=kind,
        statement_path=raw["statement"],
        judge_path=raw["judge"],
        starts_at=raw["startsAt"],
        ends_at=raw["endsAt"],
        estimated_duration_ms=raw["estimatedDurationMs"],
        total_memory_mb=raw["totalMemoryMb"],
        resources=list(raw.get("resources", [])),
        view=view,
        stats_tags=tuple(stats_tags),
        language_mem_mb=language_mem_mb,
        fingerprint=fingerprint(directory),
        directory=directory,
        tracks=_tracks(raw.get("tracks")),
    )


def _language_mem_mb(raw: object) -> dict[str, int]:
    """Validate `meta.json`'s optional `languageMemMb`, defaulting to empty.

    Shape only: `{"cpp": 512, "c": 512}`. Which languages exist is the
    sandbox's business -- an unknown key is not refused here, because a pack
    written before a language was added (or after one was removed) should still
    load; `--check-pack` warns about keys it has no default for.

    Refused rather than coerced: a string `"512"` or a zero would silently
    disable the budget check that this field exists to enable.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise LoadError(
            f"languageMemMb must be an object of language -> MB, got "
            f"{type(raw).__name__}")
    result = {}
    for language, value in raw.items():
        if not isinstance(language, str) or not language:
            raise LoadError(f"languageMemMb keys must be non-empty strings, got {language!r}")
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise LoadError(
                f"languageMemMb[{language!r}] must be a positive integer, got {value!r}")
        result[language] = value
    return result


def _check_all_files_readable(directory: str) -> None:
    """Every file will be shipped as UTF-8 text; prove that now, not later.

    `files()` reads each one with `open(..., encoding="utf-8")` and the
    dispatch path calls it per game. A binary file in the pack -- an icon, a
    stray `.pyc`, a compressed asset -- therefore loaded fine at startup and
    raised `UnicodeDecodeError` on the *first dispatch*, which is a 500 to the
    sandbox in the middle of a match rather than a startup complaint.

    Reading everything once at load costs microseconds for a pack of this
    size (five files, tens of KB) and turns a runtime failure into the same
    "skip this problem and log it" path every other validation error takes.

    **This does not make the pack text-only on purpose.** It makes the
    constraint explicit: the protocol ships `files` as a JSON map of strings,
    so there is no way to ship bytes without an encoding layer, and inventing
    one (base64 with a flag) is a protocol change. If a pack ever needs
    binary assets, that is the decision to make -- not a silent crash.
    """
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                f.read()
        except UnicodeDecodeError as exc:
            raise LoadError(
                f"file {name!r} is not valid UTF-8 ({exc.reason} at byte "
                f"{exc.start}); packs ship as text, so a binary file would "
                f"fail at dispatch instead of here"
            ) from None
        except OSError as exc:
            raise LoadError(f"file {name!r} is unreadable: {exc}") from None


def _tracks(raw: object) -> tuple[dict, ...]:
    """Validate `meta.json`'s `tracks`, defaulting to one unnamed contest.

    A track is a separate contest on the same problem (L48): its own pool,
    rating, ladder and freeze. The platform does not police what makes the
    human track human -- that is a rule the statement states and players keep.
    What this validates is only the shape, because the value is written to
    `problems.tracks` once and the server keys every query on it afterwards.

    `rule` is optional free text shown beside the track. `name` defaults to the
    id so a minimal declaration (`[{"id": "ai"}]`) is valid.
    """
    if raw is None:
        return DEFAULT_TRACKS
    if not isinstance(raw, list) or not raw:
        raise LoadError("tracks must be a non-empty list")
    if len(raw) > MAX_TRACKS:
        raise LoadError(f"at most {MAX_TRACKS} tracks, got {len(raw)}")
    tracks = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            raise LoadError(f"each track must be an object, got {type(item).__name__}")
        track_id = item.get("id")
        if not isinstance(track_id, str) or not TRACK_ID_PATTERN.match(track_id):
            raise LoadError(
                f"track id must match {TRACK_ID_PATTERN.pattern}, got {track_id!r}")
        if track_id in seen:
            raise LoadError(f"duplicate track id {track_id!r}")
        seen.add(track_id)
        name = item.get("name", track_id)
        if not isinstance(name, str) or not name:
            raise LoadError(f"track {track_id!r}: name must be a non-empty string")
        track = {"id": track_id, "name": name}
        if "rule" in item:
            if not isinstance(item["rule"], str):
                raise LoadError(f"track {track_id!r}: rule must be a string")
            track["rule"] = item["rule"]
        tracks.append(track)
    return tuple(tracks)


def _check_filename(field: str, name: object) -> None:
    """A pack filename must be one flat name, whatever field it came from.

    The same rule for `statement`, `judge` and every resource: a path separator,
    a `.`/`..`, or a NUL would let a pack write outside its own directory once
    the dispatch copies these names into the judge's tree.
    """
    if not isinstance(name, str):
        raise LoadError(f"{field} must be a string, got {type(name).__name__}")
    if "/" in name or "\\" in name or chr(0) in name or name in (".", ".."):
        raise LoadError(f"{field} must be a plain filename, got {name!r}")


def fingerprint(directory: str) -> str:
    """SHA-256 over every file's relative path and content.

    Path included so a rename changes the result; `\\0` as the separator so a
    path cannot be crafted to collide with content.
    """
    digest = hashlib.sha256()
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        with open(path, "rb") as f:
            digest.update(f.read())
        digest.update(b"\0")
    return digest.hexdigest()