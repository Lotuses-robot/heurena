#!/usr/bin/env python3
"""Reference judge for the sum-engineering pack.

One instance per record: the seed is `n`. The judge writes `n` to the player's
standard input, closes it, and reads one line back. That is the whole shape of
an AtCoder-heuristic problem, and this pack exists to show it.

## Why stdin and not a file

The first version of this pack put the seed in a file the player opened. That
worked, but it taught the wrong shape: AHC problems give their input on
standard input, and a submission written to read `heurena.json` would have to
be rewritten for any real contest. `close_stdin` is what makes the ordinary
shape possible -- without it a player that reads to end-of-stream blocks until
the wall clock kills it.

## What it returns (contract §九)

    {"score": 1 or 0, "reason": "...", "tags": ["correct" | "wrong"]}

Score is a uint32; a wrong or crashed program is a zero, not an error (X27).
`reason` is required and non-empty; the platform counts it and never reads it.
"""

import json
import sys

from rpc_client import CompileFailed, Sandbox, Violation

#: What a correct answer is worth. One point per instance, so the total is the
#: number of instances answered correctly -- the simplest scoreboard there is.
POINTS = 1


def main() -> int:
    box = Sandbox()
    try:
        try:
            player = box.spawn("a")
        except CompileFailed as exc:
            # The driver would write this itself if we let the exception
            # escape; catching it lets us carry the compiler's words, which is
            # the only place the author can see why their code did not build.
            box.finish({
                "score": 0,
                "reason": "compile_failed",
                "tags": ["compile_failed"],
                "compileFailed": {"a": (exc.stderr or "")[:2000]},
            })
            return 0

        n = _seed()
        # The input. One line, the way the statement says.
        player.write(f"{n}\n")
        # **Close before reading.** A player that reads to end-of-stream --
        # which is what a normal AHC submission does -- blocks until this
        # happens. Writing more after closing is a violation, so the order is
        # write, close, read, and never another write.
        player.close_stdin()

        line = player.read_line(4096)
        player.kill()
        facts = player.wait()

        mine = _my_output(line)
        expected = _expected(n)
        score, reason, tag = _judge(mine, expected, facts)
        box.finish({
            "score": score,
            "reason": reason,
            "tags": [tag],
            "data": {"expected": expected, "got": mine},
        })
    except Violation as exc:
        # A player that misbehaved: refused to answer, wrote garbage, or died.
        # That is a zero for this instance, not a platform error (X27).
        box.finish({
            "score": 0,
            "reason": exc.kind,
            "tags": ["violation"],
        })
    return 0


def _seed() -> int:
    """This instance's `n`, from the file the platform puts beside the judge.

    Still `heurena.json`, and still only the judge's: it carries the seed, not
    the input. Turning a seed into input is the pack's job -- for this problem
    the input is the seed itself, which is why the two look alike here. A
    problem with a real generator would build the input from `n` and write
    that instead.
    """
    with open("heurena.json", encoding="utf-8") as f:
        return int(json.load(f)["seed"])


def _expected(n: int) -> int:
    return n * (n + 1) // 2


def _my_output(line: str | None) -> int | None:
    if line is None:
        return None
    try:
        return int(line.strip())
    except ValueError:
        return None


def _judge(got, expected, facts) -> tuple[int, str, str]:
    if got is None:
        return 0, "no_output", "wrong"
    if got == expected:
        return POINTS, "correct", "correct"
    return 0, "wrong_answer", "wrong"


if __name__ == "__main__":
    sys.exit(main())
