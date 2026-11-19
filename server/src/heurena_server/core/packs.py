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
from dataclasses import dataclass

ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

#: Filenames the dispatch layer writes into the judge's directory, on top of
#: whatever the pack ships. A pack file with one of these names would be
#: silently overwritten. `heurena.json` is core's; player filenames belong to
#: the problem type but have to be refused here, because this is the only place
#: that looks at every file in the pack.
RESERVED_NAMES = frozenset({"heurena.json", "player_a.py", "player_b.py"})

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

    if raw["endsAt"] <= raw["startsAt"]:
        raise LoadError("endsAt must be after startsAt")

    for field in ("estimatedDurationMs", "totalMemoryMb"):
        value = raw[field]
        if not isinstance(value, int) or value <= 0:
            raise LoadError(f"{field} must be a positive integer, got {value!r}")

    for field in ("statement", "judge"):
        path = os.path.join(directory, raw[field])
        if not os.path.isfile(path):
            raise LoadError(f"{field} file not found: {raw[field]}")

    for name in raw.get("resources", []):
        if not os.path.isfile(os.path.join(directory, name)):
            raise LoadError(f"resource file not found: {name}")

    for name in os.listdir(directory):
        if name in RESERVED_NAMES:
            raise LoadError(f"reserved filename in pack: {name}")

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
        fingerprint=fingerprint(directory),
        directory=directory,
    )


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