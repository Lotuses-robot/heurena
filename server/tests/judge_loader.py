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

import os
import sys
import types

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

    module.Sandbox = object
    module.Violation = Violation
    sys.modules["rpc_client"] = module
    return module


def pack_dir(pack: str) -> str:
    """Absolute path of a pack directory under `problems/`."""
    return os.path.join(PACKS, pack)


def load_judge(pack="gomoku", name="judge_under_test", sandbox=None):
    """Exec a pack's judge source with `main()` removed.

    `sandbox` is what `rpc_client.Sandbox()` should return, for tests that
    need to run `main()`. Left out, the judge's `Sandbox` is a bare object and
    only the pure functions are usable.

    `name` should be unique per pack+test so two loaded judges are distinct
    modules rather than one overwriting the other.
    """
    rpc = rpc_client()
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
        source = f.read().rstrip()
    if source.endswith("main()"):
        source = source[: -len("main()")]

    module = types.ModuleType(name)
    module.__file__ = judge
    exec(compile(source, judge, "exec"), module.__dict__)
    return module