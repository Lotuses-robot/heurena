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
    "limits",
)

#: The four limits every pack must declare, all positive integers.
#:
#: They are the whole of the resource budget now. `cpuMs` is the CPU a player
#: may burn, `wallMs` the wall clock it may take, `playerMemMb` the memory of
#: **one** player (there is no longer a shared total -- `playerMemMb` maps onto
#: one isolate box's `--cg-mem`), and `procLimit` how many processes/threads it
#: may start.
LIMIT_NAMES = ("cpuMs", "wallMs", "playerMemMb", "procLimit")

#: Memory a pack gives its judge when it does not declare `judgeMemMb`.
#:
#: The judge is a Python process reading two programs and holding a board; 64
#: MB was the allowance `checkpack` used before this field existed, so an
#: undeclared pack keeps the budget it had.
DEFAULT_JUDGE_MEM_MB = 64

#: The range `playerMemMb` may take. The floor is the smallest a Python
#: interpreter plus a program has ever measured in a box; the ceiling stops a
#: typo (or a pack written for a bigger machine) from reserving an impossible
#: amount. Both are admission arithmetic, not sandbox limits.
MIN_PLAYER_MEM_MB = 64
MAX_PLAYER_MEM_MB = 4096

#: How much wall clock the whole evaluation gets, as a multiple of one player's
#: `limits.wallMs`, plus a fixed allowance for the judge to report.
#:
#: **The same number in two places is the bug this constant prevents.** The
#: contract's rule is `evaluationWallMs > 2 x limits.wallMs`, `/work` has to
#: send the value it checked, and `checkpack` has to check the value `/work`
#: sends -- so both read this function.
#:
#: The multiple is two because the players run concurrently: each gets its own
#: `wallMs` from its own start, so the outer clock has to be at least their
#: max. The overhead is what makes the comparison **strict**: after the slower
#: player is stopped, the judge still has to notice, collect the facts and
#: answer. A value of exactly `2 x wallMs` would leave that reporting inside
#: the players' own budget, and a judge that finishes just as the last player
#: times out would be killed before it could say which player hung -- the
#: record would say `wall_killed` and blame nobody.
EVALUATION_WALL_MULTIPLE = 2

#: The judge's reporting window, in milliseconds, on top of the players' max.
#: It is `checkpack`'s old `REPORT_OVERHEAD_MS`: the number that was already
#: being subtracted when the comparison lived on the other side.
EVALUATION_REPORT_OVERHEAD_MS = 5_000

#: The problem types a pack may declare. Each one has its own tables and its
#: own handler; `problems.kind` has a CHECK mirroring this list, which is why a
#: new kind is a schema migration and not just a line here.
KNOWN_KINDS = frozenset({"versus", "engineering"})

#: The largest seed an engineering pack may declare: `u64::MAX`, the type the
#: seeds are (X14). They travel as decimal strings because u64 exceeds JSON's
#: 2^53 exact-integer range, so a number would round on the way through any
#: JavaScript client; the bound here is what a u64 reader can still parse.
MAX_SEED = 2**64 - 1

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
    limits: dict[str, int]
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

    #: An engineering pack's fixed instance seeds, in decimal string form.
    #:
    #: The contest is "the same instances for everyone, one ruler": every
    #: submission runs exactly these seeds, in this order, and that is what
    #: makes two scores comparable (X14). Empty for a versus pack, which has no
    #: such list -- the two kinds are checked against opposite rules below.
    seeds: tuple[str, ...] = ()

    #: An engineering pack's after-the-contest re-run, if it declares one.
    #:
    #: `(seeds, timeout_ms)`: a second seed list, and how long the whole system
    #: test may run past `endsAt` before it is force-finished (X46). `None`
    #: timeout means "use the default", which belongs to the engineering type
    #: and not to the loader. `None` for the field itself means "no system
    #: test", which is a different statement from an empty seed list.
    system_test: tuple[tuple[str, ...], int | None] | None = None

    #: Memory the judge process may use, in MB. Optional in `meta.json`,
    #: defaulting to `DEFAULT_JUDGE_MEM_MB`.
    #:
    #: The judge runs outside the players' sandbox, so this reserves nothing in
    #: a cgroup; it is the number the driver puts on the judge's own box (and,
    #: with the players, the admission reservation -- `最终架构-isolate.md`
    #: §3.3).
    judge_mem_mb: int = DEFAULT_JUDGE_MEM_MB

    #: The pack's own renderer, if it ships one. Served like a resource; the
    #: frontend loads it and calls its `render(data)` with what the judge put
    #: in `outcome.data` (L57). The platform does not interpret it.
    view: str | None = None

    def files(self) -> dict[str, str]:
        """Every pack file except `meta.json`, read verbatim.

        Read fresh each call: a pack directory is small and the alternative is
        a cache whose staleness nobody can predict.

        **Includes the statement and view even though the judge does not need
        them.** `/work` now selects what the judge gets through `judge_files`;
        this method is the raw directory read, used by the resource endpoints
        too, where the whole pack is the right answer.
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

    def judge_files(self) -> dict[str, str]:
        """What the judge is given: its entry file and every declared resource.

        **Not the players' code, and not anything else the directory happens to
        hold.** This is the fix for Z1: the old dispatch merged the pack's
        files and the players' files into one map, so a submission named
        `judge.py` would overwrite the judge -- as root, outside the sandbox,
        holding the RPC socket. Here the judge's map is built from the pack
        alone, and a player's only entry point is `players.<side>.source`.

        `statement.md` and the view are deliberately absent: they are for
        people and the browser, and the judge has never read them.

        A declared resource missing from disk is skipped rather than raised on.
        `load_pack` already proved it was there; losing it between startup and
        dispatch is a deployment mistake that the dispatch path turns into a
        500, and that is the honest answer.
        """
        names = [self.judge_path, *self.resources]
        result = {}
        for name in names:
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

    seeds, system_test = _seeds_and_system_test(kind, raw)
    # **After the required-field check, so a pack that predates a field is told
    # which one is missing.** Read in the other order, `raw["limits"]` on a
    # pack without it would be a `KeyError` and `load_all` would log an
    # unexpected crash instead of the name of the field.

    limits = _limits(raw["limits"])
    judge_mem_mb = _judge_mem_mb(raw.get("judgeMemMb"))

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
        limits=limits,
        seeds=seeds,
        system_test=system_test,
        resources=list(raw.get("resources", [])),
        view=view,
        stats_tags=tuple(stats_tags),
        judge_mem_mb=judge_mem_mb,
        fingerprint=fingerprint(directory),
        directory=directory,
        tracks=_tracks(raw.get("tracks")),
    )


def _seeds_and_system_test(
        kind: str, raw: dict) -> tuple[tuple[str, ...], tuple[tuple[str, ...], int | None] | None]:
    """Validate the fields only an engineering pack may have.

    The two kinds are checked against **opposite** rules, and both directions
    matter. An engineering pack without `seeds` has no instances to run; a
    versus pack *with* one has declared something its games would silently
    ignore -- a typo'd field name that happened to land on a real one would
    otherwise look accepted and change nothing. Refusing both is what makes
    "does this pack mean what it says" answerable from `meta.json` alone.

    `systemTest` follows `seeds` (contract §十): it is that pack's second batch
    of instances, so it has no meaning on a kind that has no first batch.
    """
    if kind != "engineering":
        present = [name for name in ("seeds", "systemTest") if name in raw]
        if present:
            raise LoadError(
                f"{', '.join(present)} is only for engineering packs, and this "
                f"pack's kind is {kind!r}")
        return (), None

    if "seeds" not in raw:
        raise LoadError("an engineering pack must declare seeds")
    seeds = _seed_list("seeds", raw["seeds"])

    # Engineering takes the platform-wide track ceiling, the same as versus.
    #
    # It used to require exactly one (X20). The reason given was that "a
    # submission scores against one fixed seed list and a second track would
    # mean a second leaderboard over the same instances with no rule saying how
    # they relate". That is still true -- both tracks run the *same* `seeds`,
    # and their boards are not comparable in the sense of being different
    # contests. But "separate ranking of the same instances" is exactly what
    # a honour-system split wants (one track for unaided work, one for
    # AI-assisted), and the platform now says so instead of forbidding it.
    #
    # X20 revised 2026-11-29: engineering may declare 1..MAX_TRACKS tracks.
    # They share `seeds` and `systemTest`; only the leaderboards differ.
    tracks = raw.get("tracks")
    if tracks is not None:
        if not isinstance(tracks, list) or not tracks:
            raise LoadError(
                "tracks must be a non-empty list, got "
                f"{type(tracks).__name__ if not isinstance(tracks, list) else 'an empty list'}")
        if len(tracks) > MAX_TRACKS:
            raise LoadError(
                f"at most {MAX_TRACKS} tracks, got {len(tracks)}")

    system_test = raw.get("systemTest")
    if system_test is None:
        return seeds, None
    if not isinstance(system_test, dict):
        raise LoadError(
            f"systemTest must be an object, got {type(system_test).__name__}")
    if "seeds" not in system_test:
        # An empty object is the tempting way to write "no system test"; the
        # documented way is to leave the block out. Accepting `{}` would give
        # the field two spellings and only one of them obvious at a glance.
        raise LoadError("systemTest must declare seeds, or be left out entirely")
    st_seeds = _seed_list("systemTest.seeds", system_test["seeds"])

    timeout = system_test.get("timeoutMs")
    if timeout is not None and (
            not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0):
        raise LoadError(
            f"systemTest.timeoutMs must be a positive integer, got {timeout!r}")
    return seeds, (st_seeds, timeout)


def _seed_list(field: str, raw: object) -> tuple[str, ...]:
    """One `seeds` array: non-empty, decimal strings within u64, no repeats.

    Duplicates are refused because a seed **is** the instance: the same number
    twice would run the identical input twice and count it twice, inflating a
    score by repeating the part of it the submission happens to be good at.

    `str.isdigit` is not the check: it accepts non-ASCII digits that
    `int()` happens to parse but a u64 reader in another language would not,
    and it accepts "007" and "0x10" ambiguities of spelling. A seed is the
    shortest decimal spelling of a number, so that is what is accepted.
    """
    if not isinstance(raw, list):
        raise LoadError(f"{field} must be a list, got {type(raw).__name__}")
    if not raw:
        raise LoadError(f"{field} must not be empty")
    seen = set()
    for item in raw:
        if not isinstance(item, str) or not item.isascii() or not item.isdigit():
            raise LoadError(
                f"{field} must hold decimal strings, got {item!r}")
        if len(item) > 1 and item[0] == "0":
            raise LoadError(
                f"{field} entry {item!r} has a leading zero; write the number "
                f"the way it would be printed")
        if int(item) > MAX_SEED:
            raise LoadError(
                f"{field} entry {item!r} is above u64::MAX ({MAX_SEED})")
        if item in seen:
            raise LoadError(f"{field} repeats the seed {item!r}")
        seen.add(item)
    return tuple(raw)


def _limits(raw: object) -> dict[str, int]:
    """Validate `meta.json`'s `limits`, the pack's whole resource budget.

    Every one of `LIMIT_NAMES` is required and must be a positive integer.
    Refused rather than defaulted: a pack that forgot `playerMemMb` would
    otherwise be handed one silently, and the number that runs the evaluation
    would not be the number anybody wrote down -- which is exactly the
    two-meanings problem (`totalMemoryMb`) this field replaces.

    `bool` is refused explicitly: `True` is an `int` in Python, and a pack
    declaring `"cpuMs": true` deserves an error, not a one-millisecond budget.
    """
    if not isinstance(raw, dict):
        raise LoadError(f"limits must be an object, got {type(raw).__name__}")
    missing = [name for name in LIMIT_NAMES if name not in raw]
    if missing:
        raise LoadError(f"limits is missing {', '.join(missing)}")
    result = {}
    for name in LIMIT_NAMES:
        value = raw[name]
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise LoadError(f"limits.{name} must be a positive integer, got {value!r}")
        result[name] = value

    # `playerMemMb` has bounds the others do not: it is not a runtime knob but
    # the per-player box size and, through `problems.admission_memory_mb`, the
    # admission reservation. A typo of 51200 would reserve 100 GB and stall the
    # gate for everyone; 8 would kill every interpreter at startup.
    memory = result["playerMemMb"]
    if not MIN_PLAYER_MEM_MB <= memory <= MAX_PLAYER_MEM_MB:
        raise LoadError(
            f"limits.playerMemMb must be between {MIN_PLAYER_MEM_MB} and "
            f"{MAX_PLAYER_MEM_MB} MB, got {memory}")
    return result


def _judge_mem_mb(raw: object) -> int:
    """Validate `meta.json`'s optional `judgeMemMb`, defaulting to 64.

    Optional because most packs need no more than the default, and requiring it
    would be a field every author copies without thinking. Present-and-wrong is
    still an error: a string `"64"` or a zero would silently change the judge's
    box to something nobody declared.
    """
    if raw is None:
        return DEFAULT_JUDGE_MEM_MB
    if not isinstance(raw, int) or isinstance(raw, bool) or raw <= 0:
        raise LoadError(f"judgeMemMb must be a positive integer, got {raw!r}")
    return raw


def evaluation_wall_ms(limits: dict[str, int]) -> int:
    """The whole evaluation's wall clock, from one player's.

    **The one definition.** `/work` sends this; `checkpack` checks it; the
    record's deadline is computed from it. Three places that used to derive
    the number differently (`estimatedDurationMs x 2`, `LIMITS.wallMs`, and a
    deadline in `dispatch`) are now one function (`最终架构-isolate.md` §4.3).
    `estimatedDurationMs` itself is gone from the pack format (X22): it was the
    third clock, and the derivative below never actually used it.

    It is `EVALUATION_WALL_MULTIPLE x wallMs + EVALUATION_REPORT_OVERHEAD_MS`,
    which is strictly greater than `2 x wallMs` -- the contract's rule, and
    the reason the overhead term exists rather than a bare multiple.
    """
    return (EVALUATION_WALL_MULTIPLE * limits["wallMs"]
            + EVALUATION_REPORT_OVERHEAD_MS)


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