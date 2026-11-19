"""Load `problems/gomoku/judge.py` without running its `main()`.

Shared by every test that drives the judge. It exists because the judge is a
script, not a library: importing it runs a game against a real sandbox. The
tests cut the entry-point call and stub `rpc_client`, which is the judge's
only dependency besides the standard library.

**The stub is installed once and reused.** Two test modules each installing
their own `rpc_client` would leave whichever loaded first in `sys.modules`,
and the second one's `Violation` would never be raised -- which produced a
`TypeError: __init__() takes 2 positional arguments` that looked like a bug
in the judge.
"""

import os
import sys
import types

PACK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                    "problems", "gomoku")
JUDGE = os.path.join(PACK, "judge.py")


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


def load_judge(name="renju_judge_under_test", sandbox=None):
    """Exec the judge's source with `main()` removed.

    `sandbox` is what `rpc_client.Sandbox()` should return, for tests that
    need to run `main()`. Left out, the judge's `Sandbox` is a bare object and
    only the pure functions are usable.
    """
    rpc = rpc_client()
    if sandbox is not None:
        rpc.Sandbox = sandbox

    if PACK not in sys.path:
        sys.path.insert(0, PACK)

    with open(JUDGE, encoding="utf-8") as f:
        source = f.read().rstrip()
    if source.endswith("main()"):
        source = source[: -len("main()")]

    module = types.ModuleType(name)
    module.__file__ = JUDGE
    exec(compile(source, JUDGE, "exec"), module.__dict__)
    return module