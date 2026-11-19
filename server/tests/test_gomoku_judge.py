"""The gomoku judge's own logic, without a sandbox.

`play()` takes two handles and never touches the network, so the whole game
loop is testable with a fake handle. That matters because the judge is where a
result is *decided* -- the platform only stores what it says -- and the two
facts a result carries (who is blamed, and why) came apart once already.

Found by probe D against the real judge: a player who put a stone on an
occupied square was reported as `a_violation` while the `reason` field named
`b`. The verdict was inverted, so the innocent player would have been frozen
and their match aborted (L22/L25) while the cheater carried on.
"""

import os
import sys
import types
import unittest

#: The fixture judge, not the real problem pack. `problems/gomoku` is the
#: renju pack now and has its own tests (test_renju.py, test_renju_judge.py);
#: this file covers the simple judge that e2e and the probes still run.
JUDGE = os.path.join(os.path.dirname(__file__), "fixtures", "gomoku", "judge.py")


def load_judge():
    """Import judge.py without running its `main()`.

    `main()` reads heurena.json, builds a Sandbox from HEURENA_SOCKET, and
    calls `box.finish(...)` -- none of which exists here. Importing the module
    the normal way would run it. Everything `play()` needs is a pure function,
    so the entry-point call is cut and `rpc_client` is stubbed.
    """
    if "rpc_client" not in sys.modules:
        rpc = types.ModuleType("rpc_client")

        class Violation(Exception):
            def __init__(self, kind):
                self.kind = kind

        rpc.Sandbox = object
        rpc.Violation = Violation
        sys.modules["rpc_client"] = rpc

    with open(JUDGE, encoding="utf-8") as f:
        source = f.read()
    if source.rstrip().endswith("main()"):
        source = source.rstrip()[: -len("main()")]

    module = types.ModuleType("gomoku_judge")
    module.__file__ = JUDGE
    exec(compile(source, JUDGE, "exec"), module.__dict__)
    return module


judge = load_judge()


class FakePlayer:
    """A handle the judge can talk to, answering from a fixed script.

    The judge writes the opponent's move and reads one line back, so the fake
    only has to replay its script in order. Running out is a closed output,
    which the judge treats as a forfeit -- useful, and not what these tests
    are about.
    """

    def __init__(self, *answers):
        self.answers = list(answers)
        self.seen = []

    def write(self, text):
        self.seen.append(text.strip())

    def read_line(self, max_bytes=64):
        return self.answers.pop(0) if self.answers else None


class TestViolationSide(unittest.TestCase):
    """An illegal move must blame the player who made it."""

    def play_until_violation(self, black, illegal_side):
        """Both sides play the first empty square; `illegal_side` replays one.

        The illegal square is the one `illegal_side` played on its own first
        turn. Neither fake tracks the board -- the judge does -- so the answer
        is scripted per side rather than computed.
        """
        # Player a always plays (0,0), player b always plays (0,1). By the
        # second move of either, the square it wants is taken.
        cheater = FakePlayer(*["move 0 0"] * 20)
        honest = FakePlayer(*["move 0 1", "move 1 1", "move 2 2", "move 3 3"] * 5)

        handles = {
            "a": cheater if illegal_side == "a" else honest,
            "b": cheater if illegal_side == "b" else honest,
        }
        return judge.play(handles, black, "seed")

    def test_a_replaying_a_square_blames_a(self):
        result = self.play_until_violation(black="a", illegal_side="a")
        self.assertEqual(result["result"], "a_violation", result)

    def test_a_replaying_a_square_blames_b(self):
        result = self.play_until_violation(black="b", illegal_side="b")
        self.assertEqual(result["result"], "b_violation", result)

    def test_the_reason_names_the_same_side_as_the_verdict(self):
        """The two halves of one answer must agree.

        `result` is what the platform acts on; `reason` is what a person reads
        when they are told their code was rejected. When they disagree, the
        person is told the wrong player cheated.
        """
        for black in ("a", "b"):
            with self.subTest(black=black):
                result = self.play_until_violation(black, illegal_side="a")
                blamed = result["result"].split("_")[0]
                self.assertIn(f"{blamed} played", result["reason"], result)


class TestWinSide(unittest.TestCase):
    ROWS = {
        # a plays row 0, b plays row 1. Since the sides alternate, a's row
        # fills first when a is black, and b's does when b is black -- but
        # only if each only ever touches its own row, which these scripts do.
        "a": ["move 0 %d" % c for c in range(10)],
        "b": ["move 1 %d" % c for c in range(10)],
    }

    def test_five_in_a_row_wins_for_the_side_that_placed_it(self):
        result = judge.play(
            {"a": FakePlayer(*self.ROWS["a"]), "b": FakePlayer(*self.ROWS["b"])},
            black="a", seed="seed")
        self.assertEqual(result["result"], "a_win", result)
        self.assertEqual(result["reason"], "five_in_a_row")
        self.assertEqual(result["moves"], 9)

    def test_the_same_for_b_black(self):
        result = judge.play(
            {"a": FakePlayer(*self.ROWS["a"]), "b": FakePlayer(*self.ROWS["b"])},
            black="b", seed="seed")
        self.assertEqual(result["result"], "b_win", result)


class TestForfeit(unittest.TestCase):
    def test_a_side_that_closes_its_output_loses(self):
        # The honest side never answers, so it forfeits on its first turn.
        a = FakePlayer()
        b = FakePlayer(*["move 5 5"] * 5)
        result = judge.play({"a": a, "b": b}, black="a", seed="seed")
        self.assertEqual(result["result"], "b_win", result)
        self.assertIn("a", result["reason"])

    def test_a_side_that_sends_garbage_loses(self):
        a = FakePlayer("I resign", *["move 1 1"] * 5)
        b = FakePlayer(*["move 5 5"] * 5)
        result = judge.play({"a": a, "b": b}, black="a", seed="seed")
        self.assertEqual(result["result"], "b_win", result)


if __name__ == "__main__":
    unittest.main()