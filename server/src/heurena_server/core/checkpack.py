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
3. **The budget arithmetic.** `meta.json`'s `limits` against each other: a
   player `wallMs` whose doubled value is not above it plus reporting time
   never fires, and a hung player takes the whole evaluation down as
   `wall_killed` instead of losing the game. (The memory arithmetic that used
   to live here is gone: each player has its own box with its own limit, so
   the fields no longer have to add up. `packs` checks their own bounds at
   load time.)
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

#: The four fields `versus.rules.outcomes.parse_outcome` requires. Kept here
#: as literals rather than imported: this tool must work on a pack whose
#: `kind` is not yet supported by any handler, and importing the versus rules
#: would couple pack validation to one problem type.
OUTCOME_FIELDS = ("result", "reason", "aTags", "bTags")

#: The outcome fields per kind, and the fact that a kind is **missing from this
#: table** is the signal that its outcome check does not exist yet.
#:
#: The research for the engineering type found the hole this table closes: the
#: check was versus's fields written as a literal, so an engineering judge --
#: whose outcome is `score`/`reason`/`tags` (contract §九) -- was reported as
#: broken for answering its own contract. A kind with no entry is skipped
#: rather than guessed at: a wrong error is worse than no check, because it
#: teaches the author to ignore this tool.
OUTCOME_FIELDS_BY_KIND: dict[str, tuple[str, ...]] = {
    "versus": OUTCOME_FIELDS,
}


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
        if pack.kind in OUTCOME_FIELDS_BY_KIND:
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

    class CompileFailed(Exception):
        """What `Sandbox.spawn` raises when a submission does not build.

        Contract §2.2. A judge catches it to word its own verdict; the driver
        writes the loss either way. The stub has to carry the name or every
        migrated judge fails at import and `--check-pack` reports the pack as
        broken when it is not.
        """

        def __init__(self, side, stderr="", reason=""):
            self.side = side
            self.stderr = stderr
            self.reason = reason
            super().__init__(f"{side}: {reason or 'compilation failed'}")

    stub.Violation = Violation
    stub.SandboxError = SandboxError
    stub.CompileFailed = CompileFailed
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
    # core/ -> heurena_server/ -> src/ -> server/ -> Heurena/ -> the sibling
    # checkout of heurena-sandbox beside this repository.
    path = os.path.normpath(os.path.join(
        here, "..", "..", "..", "..", "..",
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
    """The clocks and the memory, all declared in `meta.json` now.

    Before the isolate migration these were pairs of hand-written numbers:
    `meta.json` declared one total, the judge declared what it would spend, and
    nothing connected them. There is one source now -- `meta.json`'s `limits` --
    so what is left to check is the arithmetic between the fields, and the
    judge's `LIMITS` is only compared against them as a **warning** if it
    still exists (it is going away, §三 of the contract).

    The arithmetic that has to hold, per the contract §1.2:

        evaluationWallMs  >  packs.EVALUATION_WALL_MULTIPLE x limits.wallMs

    A player whose wall clock is larger than the evaluation's never fires; the
    outer clock kills the whole evaluation as `wall_killed` and nobody is
    blamed. `checkpack` used to compute the evaluation's clock from
    `estimatedDurationMs`; `/work` now sends `evaluationWallMs` explicitly, so
    this is the one place that decides it and the one place that checks it.

    Memory needs no cross-check any more. Each player has its own box with its
    own `--cg-mem = playerMemMb`, so two players cannot crowd each other or the
    judge -- which is what `totalMemoryMb`'s `2 x mem + 64` arithmetic existed
    to prevent. The only memory checks left are the field's own bounds, done at
    load time in `packs._limits`/`packs.load_pack` (`MIN_PLAYER_MEM_MB` ..
    `MAX_PLAYER_MEM_MB`).
    """
    limits = pack.limits
    wall = limits["wallMs"]
    cpu = limits["cpuMs"]

    evaluation_wall = packs.evaluation_wall_ms(limits)
    if not evaluation_wall > packs.EVALUATION_WALL_MULTIPLE * wall:
        # Cannot happen with the derived value (the overhead term guarantees
        # it), so this fires only if `packs.evaluation_wall_ms` is changed to
        # drop that term -- the assertion is here so that change cannot ship
        # silently.
        report.error(
            f"the evaluation clock ({evaluation_wall} ms) is not above "
            f"{packs.EVALUATION_WALL_MULTIPLE} x limits.wallMs={wall}. A hung "
            f"player would never be caught. This is a bug in "
            f"`packs.evaluation_wall_ms`, not in the pack.")
    else:
        report.ok(
            f"a hung player is caught at {wall} ms, inside the evaluation's "
            f"{evaluation_wall} ms")

    if wall < cpu * 4:
        report.warn(
            f"limits.wallMs={wall} is less than 4x limits.cpuMs={cpu}; a "
            f"program doing real work may hit the wall clock instead of the "
            f"CPU limit")

    report.ok(
        f"memory: {limits['playerMemMb']} MB per player, "
        f"{pack.judge_mem_mb} MB for the judge (separate boxes)")

    _check_judge_limits_stale(pack, judge, report)


def _check_judge_limits_stale(pack: packs.Pack, judge, report: Report) -> None:
    """A judge that still carries `LIMITS` disagrees with `meta.json`.

    Contract §三: **judge.py no longer has a `LIMITS` constant.** The numbers
    live in `meta.json` once, `checkpack` checks them, the driver enforces
    them. A judge written before the migration still has one, and until it is
    rewritten the two sources can disagree -- silently, because nothing reads
    the judge's copy any more.

    A warning, not an error: during the migration a pack that still works is
    not broken, it is behind. The message names the difference so the author
    can see which number is stale.
    """
    limits = getattr(judge, "LIMITS", None)
    if limits is None:
        return
    if not isinstance(limits, dict):
        report.warn(
            "judge has a `LIMITS` that is not a dict; meta.json's `limits` is "
            "the only budget now, so this is dead code to delete")
        return

    differences = []
    for name, declared in (("cpuMs", limits.get("cpuMs")),
                           ("wallMs", limits.get("wallMs")),
                           ("playerMemMb", limits.get("memMb")),
                           ("procLimit", limits.get("procLimit"))):
        if declared is not None and declared != pack.limits[name]:
            differences.append(
                f"{name}: judge {declared} vs meta.json {pack.limits[name]}")

    if differences:
        report.warn(
            "judge still declares `LIMITS`, which nothing reads any more, and "
            "it disagrees with meta.json: " + "; ".join(differences)
            + ". meta.json's `limits` is authoritative (contract §三); delete "
              "the constant.")
    else:
        report.warn(
            "judge still declares `LIMITS`; meta.json's `limits` is the only "
            "budget now (contract §三). The constant is dead -- delete it.")


def _check_outcome_contract(pack: packs.Pack, report: Report) -> None:
    """Every `finish` payload needs the fields its own kind's contract names.

    Checked by reading the judge's source for the field names rather than by
    running a game: a judge builds its outcome in one place and returns it
    down several paths, and reaching all of them requires a scripted game.
    The static check catches the common case -- a pack written before `reason`
    and the tags joined the contract -- which is exactly the case that used to
    wedge a match.

    Which fields those are comes from `OUTCOME_FIELDS_BY_KIND`, and the caller
    only reaches this function for a kind in that table. A kind that is absent
    is skipped **silently**: the alternative is checking an engineering judge
    against versus's four names and reporting a correct pack as broken, which
    the research document found to be the exact failure this seam had.

    A judge that builds its outcome somewhere this cannot see gets a warning,
    not an error, and `--check-pack` stays useful.
    """
    fields = OUTCOME_FIELDS_BY_KIND[pack.kind]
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

    missing = [field for field in fields if field not in keys]
    if missing:
        report.error(
            f"the judge never names {', '.join(missing)} in any dict, but "
            f"every outcome must carry {', '.join(fields)} "
            f"(see docs/server-题包格式.md §5.5). An outcome missing one is "
            f"settled as a failed evaluation: the game does not count and "
            f"three in a row abort the match."
        )
    else:
        report.ok(f"the outcome carries all {len(fields)} required fields")


def _check_tags(pack: packs.Pack, judge, report: Report) -> None:
    """`statsTags` should cover the tags the judge can emit.

    **Versus only.** It calls `judge._tags(result, black)` -- a signature that
    only the versus rule module defines. An engineering judge has no sides, so
    calling it with `"a"`/`"b"` would report a warning about a function it was
    never meant to have; the check simply does not apply.

    Not an error when the vocabulary does not match: an undeclared tag is still
    counted, it just does not appear in `/stats` until it first occurs. That
    makes a client that renders a fixed set of rows quietly incomplete, which is
    worth a warning and not worth refusing the pack.
    """
    if pack.kind != "versus":
        return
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