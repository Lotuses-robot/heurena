"""`heurena-server --check-pack`: everything wrong with a pack, before it runs.

One command an author runs while writing a problem. It exists because the
server's own validation is a startup-time log line: a bad `meta.json` means
restart the server and read the log, and a bad *judge* is not checked at all
until a match is running and someone notices the games are not finishing.

What it checks, and why each one has earned its place:

1. **The pack loads.** Every rule in `packs.load_pack`: fields, referenced
   files, filenames, reserved names, `tracks`, and that every file is UTF-8.
2. **The judge can be imported without running.** This is the entry-point
   convention (see `_load_judge`), and it is the difference between "has
   tests" and "cannot be tested".
3. **The budget arithmetic.** The judge's per-player limits against the
   evaluation's total. A player `wallMs` larger than the evaluation's clock
   never fires, and a hung player takes the whole evaluation down as
   `wall_killed` instead of losing the game. This shipped broken once.
4. **The outcome contract.** `result`, `reason`, `aTags`, `bTags`. A judge
   missing any of them produces an unusable answer, and until recently that
   wedged the match permanently.
5. **`statsTags` covers what the judge emits.** Undeclared tags are invisible
   to the zero-filling in `/stats` until they first occur.
6. **The renderer's field names.** `view.js` reads `data.X`; the judge writes
   `data`. Neither the platform nor Python will ever mention a mismatch, and
   the symptom is a blank panel.

Exit code is 0 when every pack passes, 1 when any check fails, 2 when the
arguments themselves are wrong. **Warnings do not fail the run** -- they are
things that are legal but probably not intended.

    heurena-server --check-pack problems/gomoku
    heurena-server --check-pack problems/*
"""

from __future__ import annotations

import ast
import os
import re
import sys

from heurena_server.core import packs

#: Generous allowance for the judge's own memory on top of its players'.
#: The judge is a Python process reading two source files and holding a board;
#: 64 MB is far more than it needs, and leaving it unaccounted is how the
#: evaluation OOMs before any single player exceeds its own limit.
JUDGE_MEMORY_ALLOWANCE_MB = 64

#: Per-player memory ceiling the sandbox applies to each compiled language,
#: in MB, used when the pack does not declare `languageMemMb`.
#:
#: **Must match `heurena-sandbox/src/heurena_sandbox/languages.py`**, where
#: each compiled entry is `max(base, 512)`. The two numbers are written in two
#: repositories and cannot import each other (the server does not depend on
#: the sandbox), so this is the only thing keeping them in step.
#:
#: Python is deliberately absent: its ceiling is the pack's own `LIMITS.memMb`
#: and needs no adjustment, so it is already covered by the base check.
DEFAULT_LANGUAGE_MEM_MB = {"cpp": 512, "c": 512}

#: How long the judge is assumed to need to notice a dead player, collect the
#: facts and report. The number matters only in the comparison below.
REPORT_OVERHEAD_MS = 5_000

#: The four fields `versus.rules.outcomes.parse_outcome` requires. Kept here
#: as literals rather than imported: this tool must work on a pack whose
#: `kind` is not yet supported by any handler, and importing the versus rules
#: would couple pack validation to one problem type.
OUTCOME_FIELDS = ("result", "reason", "aTags", "bTags")


class Report:
    """Findings for one pack, printed at the end."""

    def __init__(self, path: str):
        self.path = path
        self.name = os.path.basename(os.path.normpath(path))
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.passed: list[str] = []

    def ok(self, message: str) -> None:
        self.passed.append(message)

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    @property
    def failed(self) -> bool:
        return bool(self.errors)


def main(paths: list[str]) -> int:
    reports = [check(path) for path in paths]

    for report in reports:
        _print_report(report)

    errors = sum(len(r.errors) for r in reports)
    warnings = sum(len(r.warnings) for r in reports)
    ok = [r for r in reports if not r.failed]
    print()
    print(f"{len(ok)}/{len(reports)} packs passed"
          + (f", {errors} error(s)" if errors else "")
          + (f", {warnings} warning(s)" if warnings else ""))
    return 0 if errors == 0 else 1


def check(path: str) -> Report:
    """Every check, in order. A failure early does not stop the later ones.

    One run should tell an author everything that is wrong, not the first
    thing: the loop this replaces was edit-restart-read-log, and repeating it
    per error is the cost this tool exists to remove.
    """
    report = Report(path)

    if not os.path.isdir(path):
        report.error(f"{path} is not a directory")
        return report

    try:
        pack = packs.load_pack(path)
    except packs.LoadError as exc:
        report.error(f"the pack does not load: {exc}")
        return report
    report.ok(f"loads as {pack.id!r}")

    judge = _load_judge(pack, report)
    if judge is not None:
        _check_entry_point(pack, judge, report)
        _check_budget(pack, judge, report)
        _check_outcome_contract(pack, report)
        _check_tags(pack, judge, report)
    _check_view(pack, report)

    return report


# ── the judge, imported but not run ─────────────────────────────────────────


def _load_judge(pack: packs.Pack, report: Report):
    """Import the judge module with its entry-point call removed.

    A judge is a script: importing it runs a whole evaluation against a real
    sandbox. Every check below needs its *definitions* (LIMITS, the tag
    table), not a game, so the call to `main()` is replaced before exec.

    Replacing rather than stripping: `main()` at module level and
    `if __name__ == "__main__": main()` are both legitimate, and cutting the
    last eight characters of the source only handles the first -- it turns the
    second into an `if` with no body, which is a SyntaxError that points at
    the wrong line. This is the same fix `tests/judge_loader.py` carries; a
    pack author should not have to know which spelling works.

    `rpc_client` is stubbed because the judge imports it at module level and
    it only exists inside the sandbox. `languages` is loaded from the sandbox
    package for the same reason, but for real rather than stubbed: it holds the
    compile commands and per-language limits, and a stub would let a pack pass
    this tool while shipping numbers the sandbox does not agree with.
    """
    import types

    stub = types.ModuleType("rpc_client")

    class Violation(Exception):
        def __init__(self, player, kind=None, message=""):
            self.player = player
            self.kind = player if kind is None else kind

    class SandboxError(Exception):
        pass

    stub.Violation = Violation
    stub.SandboxError = SandboxError
    stub.Sandbox = object
    sys.modules["rpc_client"] = stub

    problem = _provide_languages()
    if problem is not None:
        report.warn(problem)

    judge_path = os.path.join(pack.directory, pack.judge_path)
    try:
        with open(judge_path, encoding="utf-8") as f:
            source = f.read()
        tree = ast.parse(source, filename=judge_path)
        _drop_main_calls(tree)
        _fill_locations(tree)
        code = compile(ast.unparse(tree), judge_path, "exec")
    except SyntaxError as exc:
        report.error(f"judge does not parse: {exc}")
        return None

    # The judge is written to run with its own directory as cwd and on
    # sys.path (`import renju`, `open("heurena.json")`).
    previous_path = list(sys.path)
    sys.path.insert(0, pack.directory)
    sys.modules.pop("renju", None)
    try:
        module = types.ModuleType(f"checkpack_judge_{pack.id}")
        module.__file__ = judge_path
        exec(code, module.__dict__)
    except Exception as exc:                       # noqa: BLE001
        report.error(f"judge fails at import: {type(exc).__name__}: {exc}")
        return None
    finally:
        sys.path[:] = previous_path
    report.ok("judge imports without running")
    return module


def _provide_languages():
    """Put the sandbox's real `languages` module where a judge can import it.

    Returns a warning string if the sandbox package is not beside this repo, or
    None. Not an error: `--check-pack` must still be useful on a machine that
    only has Heurena checked out, and the parts of the check that do not need
    the table (loading, filenames, reserved names) still run.

    The real module, not a stub -- see `_load_judge`.
    """
    if "languages" in sys.modules:
        return None

    here = os.path.dirname(os.path.abspath(__file__))
    # core/ -> heurena_server/ -> src/ -> server/ -> Heurena/ -> Projects/
    path = os.path.normpath(os.path.join(
        here, "..", "..", "..", "..", "..", "heurena-execution",
        "heurena-sandbox", "src", "heurena_sandbox", "languages.py"))
    if not os.path.isfile(path):
        return (f"the sandbox package is not beside this repo ({path}); "
                f"judge checks that need a language table were skipped")

    import importlib.util
    spec = importlib.util.spec_from_file_location("languages", path)
    module = importlib.util.module_from_spec(spec)
    # Registered before exec: `languages.py` defines dataclasses, and the
    # decorator resolves annotations by looking its module up in `sys.modules`.
    sys.modules["languages"] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop("languages", None)
        raise
    return None


def _drop_main_calls(tree) -> None:
    """Replace a module-level `main()` call with `pass`, in place."""
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list):
            continue
        for index, statement in enumerate(body):
            if (isinstance(statement, ast.Expr)
                    and isinstance(statement.value, ast.Call)
                    and isinstance(statement.value.func, ast.Name)
                    and statement.value.func.id == "main"):
                body[index] = ast.Pass()


def _fill_locations(tree) -> None:
    """`ast.unparse` needs source locations on nodes it did not parse."""
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) is None:
            node.lineno = 1
            node.col_offset = 0
            node.end_lineno = 1
            node.end_col_offset = 0


# ── the checks ──────────────────────────────────────────────────────────────


def _check_entry_point(pack: packs.Pack, judge, report: Report) -> None:
    """A judge that runs on import cannot be unit-tested, and `play()` is
    where a verdict is decided -- so the pack that cannot be tested is the
    one whose cheating bugs reach production.

    Loadability is already proven by `_load_judge`; this only reports the
    convention the loader depends on, so an author who writes the guard knows
    it still works.
    """
    if not hasattr(judge, "main"):
        report.warn("judge has no `main()`; that is unusual but not checked")
        return
    report.ok("has a callable `main()`")


def _check_budget(pack: packs.Pack, judge, report: Report) -> None:
    """The two clocks and the two memory totals.

    Both are pairs of hand-written numbers: `meta.json` declares the budget,
    the judge declares what it will spend, and nothing else connects them.
    The arithmetic that has to hold:

        player wallMs + overhead  <  evaluation wallMs
        players' memMb + judge    <  totalMemoryMb

    The first is a **max**, not a sum: both players are spawned at the same
    moment and unisolate counts each one's clock from its own start, so the
    two run in parallel. The second *is* a sum -- all of them share one
    cgroup.
    """
    limits = getattr(judge, "LIMITS", None)
    if not isinstance(limits, dict):
        report.warn("judge has no `LIMITS` dict; budget arithmetic not checked")
        return

    wall = limits.get("wallMs")
    cpu = limits.get("cpuMs")
    mem = limits.get("memMb")
    players = getattr(judge, "MAX_PLAYERS", 2)

    for name, value in (("wallMs", wall), ("cpuMs", cpu), ("memMb", mem)):
        if not isinstance(value, int) or value <= 0:
            report.error(f"LIMITS[{name!r}] must be a positive integer, got {value!r}")
            return

    evaluation_wall = 2 * pack.estimated_duration_ms
    if wall + REPORT_OVERHEAD_MS >= evaluation_wall:
        report.error(
            f"a hung player cannot be caught: LIMITS wallMs={wall} + reporting "
            f"({REPORT_OVERHEAD_MS}) is not below the evaluation's "
            f"{evaluation_wall} ms (2 x estimatedDurationMs={pack.estimated_duration_ms}). "
            f"The outer clock fires first, the result is wall_killed, and "
            f"nobody is blamed. Lower wallMs or raise estimatedDurationMs."
        )
    else:
        report.ok(
            f"a hung player is caught at {wall} ms, inside the evaluation's "
            f"{evaluation_wall} ms")

    if wall < cpu * 4:
        report.warn(
            f"LIMITS wallMs={wall} is less than 4x cpuMs={cpu}; a program "
            f"doing real work may hit the wall clock instead of the CPU limit")

    players_mem = mem * players
    room = pack.total_memory_mb - players_mem
    if room <= JUDGE_MEMORY_ALLOWANCE_MB:
        report.error(
            f"the players alone can use {players_mem} MB ({mem} x {players}), "
            f"leaving {room} MB of totalMemoryMb={pack.total_memory_mb} for "
            f"the judge. The shared cgroup OOMs and the sandbox reports "
            f"mem_killed, which is a failed evaluation rather than a player "
            f"over its own limit. Raise totalMemoryMb above "
            f"{players_mem + JUDGE_MEMORY_ALLOWANCE_MB}.")
    else:
        report.ok(
            f"memory: {players_mem} MB of players + judge fits in "
            f"{pack.total_memory_mb} MB")

    _check_language_budget(pack, mem, players, report)


def _check_language_budget(pack: packs.Pack, mem: int, players: int,
                           report: Report) -> None:
    """The same arithmetic again, at each compiled language's real ceiling.

    `mem` is the pack's own `LIMITS.memMb` -- the Python figure. The sandbox
    raises a compiled player to a higher ceiling (`languages.py`), and this
    tool could not see that: it reported ok on a pack where two C++ players
    asked for twice the whole budget. That is M3, and it is why this check
    exists.

    The pack may declare its own figures in `languageMemMb`; whatever it does
    not declare falls back to `DEFAULT_LANGUAGE_MEM_MB`, the numbers the
    sandbox actually applies. A language whose ceiling is not above the base
    needs no second check -- the arithmetic above already covers it.
    """
    declared = {**DEFAULT_LANGUAGE_MEM_MB, **pack.language_mem_mb}

    for language in sorted(declared):
        per = declared[language]
        if per <= mem:
            continue
        players_mem = per * players
        room = pack.total_memory_mb - players_mem
        if room <= JUDGE_MEMORY_ALLOWANCE_MB:
            report.error(
                f"{language} players can use {players_mem} MB ({per} x "
                f"{players}), leaving {room} MB of totalMemoryMb="
                f"{pack.total_memory_mb} for the judge. The sandbox raises "
                f"every {language} player to {per} MB because the compiler "
                f"needs it, and this pack's total was never raised to match. "
                f"The shared cgroup OOMs and the sandbox reports mem_killed, "
                f"which aborts the match and blames nobody. Raise "
                f"totalMemoryMb above "
                f"{players_mem + JUDGE_MEMORY_ALLOWANCE_MB} (2 x {per} + "
                f"{JUDGE_MEMORY_ALLOWANCE_MB}), or drop {language} from the "
                f"languages this pack offers.")
        else:
            report.ok(
                f"memory: {language} players use {players_mem} MB ({per} x "
                f"{players}) + judge fits in {pack.total_memory_mb} MB")


def _check_outcome_contract(pack: packs.Pack, report: Report) -> None:
    """Every `finish` payload needs the four fields.

    Checked by reading the judge's source for the field names rather than by
    running a game: a judge builds its outcome in one place and returns it
    down several paths, and reaching all of them requires a scripted game.
    The static check catches the common case -- a pack written before `reason`
    and the tags joined the contract -- which is exactly the case that used to
    wedge a match.

    A judge that builds its outcome somewhere this cannot see gets a warning,
    not an error, and `--check-pack` stays useful.
    """
    judge_path = os.path.join(pack.directory, pack.judge_path)
    try:
        with open(judge_path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=judge_path)
    except (OSError, SyntaxError):
        return                                  # already reported by _load_judge

    keys: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    keys.add(key.value)

    missing = [field for field in OUTCOME_FIELDS if field not in keys]
    if missing:
        report.error(
            f"the judge never names {', '.join(missing)} in any dict, but "
            f"every outcome must carry {', '.join(OUTCOME_FIELDS)} "
            f"(see docs/server-题包格式.md §5.5). An outcome missing one is "
            f"settled as a failed evaluation: the game does not count and "
            f"three in a row abort the match."
        )
    else:
        report.ok("the outcome carries all four required fields")


def _check_tags(pack: packs.Pack, judge, report: Report) -> None:
    """`statsTags` should cover the tags the judge can emit.

    Not an error when it does not: an undeclared tag is still counted, it
    just does not appear in `/stats` until it first occurs. That makes a
    client that renders a fixed set of rows quietly incomplete, which is worth
    a warning and not worth refusing the pack.
    """
    tags_fn = getattr(judge, "_tags", None)
    if not callable(tags_fn):
        report.warn("judge has no `_tags()`; tag vocabulary not checked")
        return

    emitted: set[str] = set()
    results = ("a_win", "b_win", "draw", "a_violation", "b_violation")
    for black in ("a", "b"):
        for result in results:
            try:
                a_tags, b_tags = tags_fn(result, black)
            except Exception as exc:            # noqa: BLE001
                report.warn(f"`_tags({result!r}, {black!r})` raised {exc}")
                continue
            emitted.update(a_tags)
            emitted.update(b_tags)

    if not emitted:
        report.warn("`_tags()` produced no tags for any result")
        return

    declared = set(pack.stats_tags)
    undeclared = sorted(emitted - declared)
    if undeclared:
        report.warn(
            f"the judge can emit tags that statsTags does not declare: "
            f"{', '.join(undeclared)}. They are still counted, but they only "
            f"appear in /stats after they first occur -- a client drawing a "
            f"fixed set of rows will be missing them until then."
        )
    else:
        report.ok(f"statsTags covers all {len(emitted)} emitted tags")


def _data_keys(tree) -> tuple[set[str], set[str]]:
    """Which keys can reach `data`, and which only ever reach the outcome.

    Both spellings count, because both are used in real judges:

        {"data": {...}}           the bundle, built as a literal
        data["violator"] = ...    a field added afterwards by _annotate_view

    Checking only literals made this report four false errors on a pack that
    works (`deathStatus`, `detail` and `violator` are all added by subscript),
    and a check that cries wolf on a correct pack is worse than no check.
    """
    in_data: set[str] = set()
    top_level: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            keys = {k.value for k in node.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            if "data" in keys and keys & {"result", "aTags"}:
                top_level |= keys             # the outcome dict itself
            elif keys & {"board", "moves", "endReason"}:
                in_data |= keys               # the viewer bundle
        elif isinstance(node, ast.Assign):
            # `data["x"] = ...`, and also `collected["data"]["x"] = ...`
            for target in node.targets:
                in_data |= _subscript_keys(target, want="data")

    return in_data, top_level


def _subscript_keys(node, *, want: str) -> set[str]:
    """Keys assigned onto `node[want][<key>]`, e.g. `x["data"]["foul"] = v`.

    Also the single-level form `x[<key>]` when `x` is literally named `data`.
    """
    keys: set[str] = set()
    if not isinstance(node, ast.Subscript):
        return keys
    value = node.value
    # x["data"]["foul"] = ...
    if (isinstance(value, ast.Subscript)
            and isinstance(value.slice, ast.Constant)
            and value.slice.value == want):
        if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            keys.add(node.slice.value)
    # data["foul"] = ...  (a local variable already holding the bundle)
    elif isinstance(value, ast.Name) and value.id == want:
        if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            keys.add(node.slice.value)
    return keys


def _check_view(pack: packs.Pack, report: Report) -> None:
    """The renderer's `data.X` reads against the keys that reach `data`.

    Neither the platform nor Python can catch this: `data` is opaque to the
    server (L57) and `view.js` is JavaScript. The failure mode is a blank
    panel with no error anywhere, so a static name comparison is worth its
    false positives -- provided it does not have any on a correct pack.
    """
    if pack.view is None:
        report.ok("no renderer declared (nothing to check)")
        return

    view_path = os.path.join(pack.directory, pack.view)
    try:
        with open(view_path, encoding="utf-8") as f:
            source = f.read()
    except OSError as exc:
        report.error(f"cannot read {pack.view}: {exc}")
        return

    read = set(re.findall(r"\bdata\.([A-Za-z_$][\w$]*)", source))

    judge_path = os.path.join(pack.directory, pack.judge_path)
    try:
        with open(judge_path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=judge_path)
    except (OSError, SyntaxError):
        return

    in_data, top_level = _data_keys(tree)

    if not in_data:
        report.warn("could not find the judge's `data` bundle; renderer not checked")
        return

    never_written = sorted(read - in_data)
    if never_written:
        report.error(
            f"{pack.view} reads data.{', data.'.join(never_written)}, but the "
            f"judge never puts those keys in `data`. Nothing checks this at "
            f"runtime and the panel is simply blank for them."
        )
    else:
        report.ok(f"{pack.view} reads only keys the judge writes")

    _check_dead_parameters(tree, report)


def _check_dead_parameters(tree, report: Report) -> None:
    """A keyword parameter on a local function that no caller ever passes.

    Almost always a field that silently stopped being populated. Two are
    worth naming because both are real:

    * A `foul=` parameter left on `outcome()` while every caller switched to
      putting the shape in `extra`. The shape still reached `data` (via the
      dict literal), so nothing looked broken -- but the parameter is dead,
      and the next person to call `outcome(foul=...)` gets a field that is
      then overwritten by the literal.
    * The `gomoku-reverse` case: `foul=` was dead *and* `view.js` read
      `data.foul`, which only arrived on the paths that passed `extra`. The
      panel lost a row on exactly the paths that did not.

    Static, so it is a warning: a parameter may legitimately be passed from
    code this cannot see. But for a judge -- one file, all callers in it --
    an unpassed keyword is almost always a leftover.
    """
    for func in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        # **Keyword-only parameters only.** They cannot be passed positionally,
        # so "no call passes this name" is exact rather than a guess. A
        # regular parameter with a default can be passed by position
        # (`Forfeit(side, kind, detail)`), and matching positions across
        # nested calls is where a check like this starts producing noise.
        params = [a.arg for a in func.args.kwonlyargs]
        if not params:
            continue

        # `__init__` is called by the class name, not by its own.
        call_name = func.name
        if func.name == "__init__":
            enclosing = [n for n in ast.walk(tree)
                         if isinstance(n, ast.ClassDef)
                         and any(f is func for f in n.body)]
            if not enclosing:
                continue
            call_name = enclosing[0].name

        passed: set[str] = set()
        found = False
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == call_name):
                found = True
                passed |= {k.arg for k in node.keywords if k.arg}
        if not found:
            # Nothing calls it from this file (a hook, an entry point). Not a
            # finding: there is no "every caller" to compare against.
            continue

        dead = sorted(set(params) - passed)
        if dead:
            report.warn(
                f"`{func.name}()` declares {', '.join(dead)} but no call in "
                f"this file passes {'them' if len(dead) > 1 else 'it'}. A "
                f"keyword parameter nothing passes is usually a field that "
                f"stopped being populated.")


# ── output ──────────────────────────────────────────────────────────────────


def _print_report(report: Report) -> None:
    print(f"=== {report.name}")
    for message in report.passed:
        print(f"  ok    {message}")
    for message in report.warnings:
        print(f"  warn  {message}")
    for message in report.errors:
        print(f"  FAIL  {message}")
    if report.path != report.name:
        print(f"  ({report.path})")