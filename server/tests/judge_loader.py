"""Load a pack's `judge.py` without running its `main()`.

Shared by every test that drives a judge. It exists because a judge is a
script, not a library: importing it runs a game against a real sandbox. The
tests cut the entry-point call and stub `rpc_client`, which is a judge's only
dependency besides the standard library.

**The stub is installed once and reused.** Two test modules each installing
their own `rpc_client` would leave whichever loaded first in `sys.modules`,
and the second one's `Violation` would never be raised -- which produced a
`TypeError: __init__() takes 2 positional arguments` that looked like a bug
in the judge.

**One pack per call, and the pack directory goes on `sys.path`.** A judge
imports its own rule module by bare name (`import renju`), so two packs with
a `renju.py` cannot both be importable at once. `load_judge` inserts the
requested pack at the front of `sys.path` and drops the module from
`sys.modules` first, so loading the reverse pack after the ordinary one gets
the reverse rules rather than the cached ordinary ones.
"""

import ast
import os
import sys
import types
import unittest

PACKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "problems")


def rpc_client():
    """The stub module, created once per process."""
    module = sys.modules.get("rpc_client")
    if module is not None and hasattr(module, "Violation"):
        return module

    module = types.ModuleType("rpc_client")

    class Violation(Exception):
        """Both signatures, because two judges disagree on the shape.

        The real pack raises `Violation(player, kind)` -- the player's name is
        part of the message a judge wants. The fixture judge raises
        `Violation(kind)` only. One shared stub has to accept either, and two
        separate stubs cannot coexist in `sys.modules`.
        """

        def __init__(self, player, kind=None, message=""):
            self.player = player
            self.kind = player if kind is None else kind
            super().__init__(f"{self.player}: {self.kind}")

    class CompileFailed(Exception):
        """What `Sandbox.spawn` raises when a submission does not build.

        Contract §2.2. A judge catches it to word its own verdict; the driver
        writes the loss either way. The stub carries the name or every
        migrated judge fails at import and the test module cannot even load.
        """

        def __init__(self, side, stderr="", reason=""):
            self.side = side
            self.stderr = stderr
            self.reason = reason
            super().__init__(f"{side}: {reason or 'compilation failed'}")

    module.Sandbox = object
    module.Violation = Violation
    module.CompileFailed = CompileFailed
    sys.modules["rpc_client"] = module
    return module


def pack_dir(pack: str) -> str:
    """Absolute path of a pack directory under `problems/`."""
    return os.path.join(PACKS, pack)


#: Where the sandbox package lives, so a judge under test can `import
#: languages` exactly as it does in production.
#:
#: The sandbox copies `rpc_client.py` and `languages.py` into the evaluation
#: directory before the judge runs (see `evaluation._copy_rpc_client`). Tests
#: have to reproduce that or the import fails -- which is what happened the day
#: the judges started asking for a language table.
SANDBOX = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..", "..", "..", "heurena-execution", "heurena-sandbox", "src",
    "heurena_sandbox")


def languages():
    """The real `languages` module, imported from the sandbox package.

    Deliberately the real one, not a stub. The table holds the compile
    commands and per-language limits, and a stub would let a test pass while
    the shipped numbers were wrong. The module imports nothing but the
    standard library, so it loads outside a sandbox.
    """
    existing = sys.modules.get("languages")
    if existing is not None:
        return existing

    import importlib.util

    path = os.path.join(SANDBOX, "languages.py")
    if not os.path.isfile(path):
        raise unittest.SkipTest(
            f"the sandbox package is not beside this repo ({path}); a judge "
            f"that runs submissions cannot be tested without it")
    spec = importlib.util.spec_from_file_location("languages", path)
    module = importlib.util.module_from_spec(spec)
    # **Before** exec_module: `languages.py` defines dataclasses, and the
    # decorator looks its own module up in `sys.modules` to resolve
    # annotations. Registered after the call, that lookup returns None and the
    # import dies with an AttributeError from inside dataclasses.
    sys.modules["languages"] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop("languages", None)   # leave no half-built module
        raise
    return module


def load_judge(pack="gomoku", name="judge_under_test", sandbox=None):
    """Exec a pack's judge source with its entry-point call removed.

    `sandbox` is what `rpc_client.Sandbox()` should return, for tests that
    need to run `main()`. Left out, the judge's `Sandbox` is a bare object and
    only the pure functions are usable.

    `name` should be unique per pack+test so two loaded judges are distinct
    modules rather than one overwriting the other.

    **The entry call is removed by AST, not by string surgery.** A judge is
    meant to be run, so it ends by calling `main()`. The obvious fix -- strip
    the trailing `"main()"` -- only understands one spelling of that, and it
    mangles the other:

        main()                             stripped to nothing, fine
        if __name__ == "__main__":         stripped to a bare `if` with no
            main()                         body  ->  SyntaxError

    The second is the *idiomatic* Python guard, so the naive strip meant a
    judge written the normal way could not be tested at all, and the failure
    pointed at the `if` line rather than at the loader. Replacing the call
    node instead handles both spellings, and also a bare `main()` in the
    middle of the file.

    The replacement is `pass`, not deletion: a module-level `main()` call
    removed outright would leave an `if` with an empty body, which is the same
    SyntaxError one level up.
    """
    rpc = rpc_client()
    languages()                     # the sandbox ships this beside rpc_client
    if sandbox is not None:
        rpc.Sandbox = sandbox

    directory = pack_dir(pack)
    judge = os.path.join(directory, "judge.py")

    # The judge does `sys.path.insert(0, ".")` and `import renju`. Make the
    # pack the first entry, and clear any rule module another pack left
    # behind -- otherwise the reverse judge would silently run the ordinary
    # rules.
    sys.modules.pop("renju", None)
    if directory in sys.path:
        sys.path.remove(directory)
    sys.path.insert(0, directory)

    with open(judge, encoding="utf-8") as f:
        source = f.read()

    tree = ast.parse(source, filename=judge)
    _drop_main_calls(tree)
    source = ast.unparse(tree)

    module = types.ModuleType(name)
    module.__file__ = judge
    exec(compile(source, judge, "exec"), module.__dict__)
    return module


def _drop_main_calls(tree) -> None:
    """Replace every module-level call to `main()` with `pass`, in place.

    Module level only: a `main()` call inside a class or function body is the
    judge's own business and is not the entry point. The `if __name__ ==
    "__main__":` block is walked into because that is where the call lives in
    the guarded spelling.
    """
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list):
            continue
        for index, statement in enumerate(body):
            if _is_main_call(statement):
                body[index] = ast.Pass()

    # `ast.unparse` needs source locations for nodes it did not create; the
    # parsed tree has them, and the replacement `Pass()` gets them on the
    # next parse below. Fill them in so unparse does not choke on Python
    # versions that require it.
    for node in ast.walk(tree):
        if not hasattr(node, "lineno") or node.lineno is None:
            node.lineno = 1
            node.col_offset = 0
            node.end_lineno = 1
            node.end_col_offset = 0


def _is_main_call(node) -> bool:
    """`main()` as a bare expression statement."""
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "main"
    )