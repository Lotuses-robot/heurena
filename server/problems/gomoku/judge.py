#!/usr/bin/env python3
"""A renju judge: two players, renju rules, and a full record of the game.

Runs outside the sandbox (S3: the judge is trusted), spawns both players
inside it, and reports one outcome. Every decision about the *game* lives in
`renju.py`, which is pure and has its own tests; this file is the part that
talks to the sandbox and to the clock.

## What it returns

The platform stores the outcome verbatim and never reads anything but `result`
(L38). Everything else here is for the people looking at a finished match:

    result       one of the five legal verdicts
    reason       a short machine-readable cause
    moves        [[r, c], ...] in play order, plus timing per move
    black        "a" or "b"
    board        the final position, row-major, for a renderer
    players      per-side: how it ended, CPU, peak memory, the last stderr

The whole thing is capped at 1 MB by the platform. 225 moves of JSON is a few
kilobytes, so the cap is only ever reached by `stderr_tail`, which is trimmed
here before it goes in.

## The three clocks

The platform's `killLimits.wallMs` is twice the problem's estimate, and it
bounds the *whole* evaluation. Inside that, each player has its own 10 seconds
of thinking time, and the judge enforces it by measuring the gap between
sending a move and reading the reply. The judge's own budget must be smaller
than the platform's, or a slow game is SIGKILLed from outside before it can
report anything -- and then the record says `wall_killed` instead of naming
the player who was slow.
"""

import json
import sys
import time

sys.path.insert(0, ".")

from rpc_client import Sandbox, Violation
import renju

SIZE = 15

#: Each player's *cumulative* thinking time over the whole game.
THINKING_MS = 10_000

#: Per-player hard limits handed to the sandbox. `wallMs` here is a backstop
#: for a player that never returns at all; the real per-move limit is
#: THINKING_MS, enforced by the judge, so that a slow player is reported by
#: name rather than turned into a killed process.
LIMITS = {"wallMs": THINKING_MS + 5_000, "cpuMs": THINKING_MS + 5_000,
          "memMb": 512, "procLimit": 8}

#: How long a single move may take before the judge gives up on it. A player
#: that is merely slow is caught by the cumulative clock; this catches one
#: that is stuck.
MOVE_TIMEOUT_MS = THINKING_MS + 2_000

MAX_LINE_BYTES = 64

#: How much of a player's stderr goes into the outcome. The platform caps the
#: whole outcome at 1 MB and two players share it.
STDERR_IN_OUTCOME = 2_000


class Forfeit(Exception):
    """A side lost the game for a reason the rules name."""

    def __init__(self, side, kind, detail=""):
        self.side = side
        self.kind = kind
        self.detail = detail
        super().__init__(f"{side}: {kind}")


class BlackFoul(Exception):
    """Black made a forbidden shape. Reported separately: it is a rule
    violation, not misbehaviour, and the two get different result names."""

    def __init__(self, side, foul):
        self.side = side
        self.foul = foul
        super().__init__(f"{side}: {foul}")


def _winner(side):
    return "a" if side == "a" else "b"


def _loser(side):
    return "b" if side == "a" else "a"


class Clock:
    """Cumulative thinking time, per side.

    Time is attributed to whoever the judge is waiting on. That is the only
    definition that can be enforced: the judge cannot see inside a player.
    """

    def __init__(self):
        self.used = {"a": 0.0, "b": 0.0}

    def remaining(self, side):
        return THINKING_MS - self.used[side]

    def start(self):
        return time.monotonic()

    def add(self, side, started):
        self.used[side] += (time.monotonic() - started) * 1000.0

    def expired(self, side):
        return self.used[side] >= THINKING_MS


def ask(handle, side, opponent_last, clock):
    """Send the opponent's move and read this side's answer.

    Returns (r, c), or None for a pass. Raises Forfeit for anything that ends
    the game badly and BlackFoul when the move creates a foul shape -- the
    caller knows the board, this function does not, so foul detection is not
    here.
    """
    r, c = opponent_last
    started = clock.start()
    try:
        handle.write(f"move {r} {c}\n")
        line = handle.read_line(max_bytes=MAX_LINE_BYTES)
    except Violation as exc:
        clock.add(side, started)
        raise Forfeit(side, "protocol", exc.kind) from exc
    clock.add(side, started)

    if line is None:
        raise Forfeit(side, "exited", "closed its output")
    if clock.expired(side):
        raise Forfeit(side, "timeout", f"{clock.used[side]:.0f} ms used")

    parts = line.split()
    if parts == ["pass"]:
        return None
    if len(parts) != 3 or parts[0] != "move":
        raise Forfeit(side, "unreadable", repr(line))
    try:
        return int(parts[1]), int(parts[2])
    except ValueError:
        raise Forfeit(side, "unreadable", repr(line)) from None


def play(handles, black, seed):
    """Run one game. Returns the outcome dict, ready to send.

    `black` is "a" or "b". Colour is a renju concept and exists only in this
    file and the statement -- the platform labels sides a and b.
    """
    white = "b" if black == "a" else "a"
    board = renju.new_board(SIZE)
    clock = Clock()

    history = []            # [[r, c], ...] in play order
    per_side = {side: {"moves": 0, "usedMs": 0.0} for side in ("a", "b")}

    handles[black].write(f"start black {seed}\n")
    handles[white].write(f"start white {seed}\n")

    last = {"a": (-1, -1), "b": (-1, -1)}
    current = black

    def outcome(result, reason, *, foul=None, extra=None):
        collected = {
            "result": result,
            "reason": reason,
            "black": black,
            "seed": seed,
            "moves": history,
            "timing": {side: {"moves": per_side[side]["moves"],
                              "usedMs": round(per_side[side]["usedMs"])}
                       for side in ("a", "b")},
            "board": [["" if cell is None else
                       ("b" if cell == renju.BLACK else "w") for cell in row]
                      for row in board],
        }
        if foul is not None:
            collected["foul"] = foul
        if extra is not None:
            collected.update(extra)
        return collected

    while True:
        other = "b" if current == "a" else "a"
        try:
            answer = ask(handles[current], current, last[other], clock)
        except Forfeit as exc:
            per_side[exc.side]["usedMs"] = clock.used[exc.side]
            return outcome(
                f"{_winner(_loser(exc.side))}_win",
                f"forfeit:{exc.kind}",
                extra={"winner": _loser(exc.side), "loser": exc.side,
                       "detail": exc.detail})

        per_side[current]["usedMs"] = clock.used[current]

        if answer is None:
            if not _board_full(board):
                return outcome(f"{_winner(_loser(current))}_win",
                               "forfeit:passed",
                               extra={"winner": _loser(current),
                                      "loser": current})
            return outcome("draw", "board_full")

        r, c = answer
        if not renju.in_board(board, r, c) or board[r][c] is not None:
            return outcome(f"{_loser(current)}_win", "illegal_move",
                           extra={"winner": _loser(current), "loser": current,
                                  "detail": f"{current} played {r},{c}"})

        board[r][c] = renju.BLACK if current == black else renju.WHITE
        history.append([r, c])
        per_side[current]["moves"] += 1
        last[current] = (r, c)

        verdict = renju.evaluate(
            board, r, c, renju.BLACK if current == black else renju.WHITE)
        if verdict == "win":
            return outcome(f"{_winner(current)}_win",
                           "five_in_a_row",
                           extra={"winner": current, "loser": _loser(current)})
        if verdict in ("overline", "forbidden"):
            # Black made a foul shape: black loses, white wins. Not a
            # platform violation -- a rule of the game.
            return outcome(f"{_winner(_loser(current))}_win",
                           f"foul:{verdict}",
                           foul=verdict,
                           extra={"winner": _loser(current),
                                  "loser": current})
        if _board_full(board):
            return outcome("draw", "board_full")
        current = other


def _board_full(board):
    return all(cell is not None for row in board for cell in row)


def _player_facts(handle):
    """What the sandbox observed about a player, trimmed for the outcome."""
    try:
        facts = handle.wait()
    except Exception as exc:                     # noqa: BLE001
        # A judge that cannot collect the facts still has a verdict to send;
        # losing the diagnostics must not lose the game.
        return {"error": f"{type(exc).__name__}: {exc}"}
    tail = facts.get("stderrTail") or ""
    return {
        "status": facts.get("status"),
        "exitCode": facts.get("exitCode"),
        "signal": facts.get("signal"),
        "cpuMs": facts.get("cpuMs"),
        "wallMs": facts.get("wallMs"),
        "memPeakKb": facts.get("memPeakKb"),
        "reason": facts.get("reason"),
        "stderrTail": tail[:STDERR_IN_OUTCOME],
    }


def main():
    with open("heurena.json", encoding="utf-8") as f:
        seed = json.load(f)["seed"]

    # Same seed on every redispatch, so the same side gets black each time --
    # a game must not change shape because it was retried.
    import random
    black = "a" if random.Random(seed).random() < 0.5 else "b"

    box = Sandbox()
    files = {side: open(f"player_{side}.py", encoding="utf-8").read()
             for side in ("a", "b")}

    # A crash while spawning is the sandbox's failure, not a player's: let it
    # propagate so the evaluation is reported as failed rather than settled
    # against someone who never got to play.
    handles = {
        side: box.spawn(name=side, files={"main.py": files[side]},
                        command=["python3", "-u", "-I", "main.py"],
                        limits=LIMITS)
        for side in ("a", "b")
    }

    outcome = play(handles, black, seed)

    # Collect what happened to the side that *ended* -- that is the loser, plus
    # anyone who forfeited. The winner is still waiting for a move it will
    # never be asked for, so `wait()` on it would block until the sandbox's
    # wall clock killed it: measured 15 seconds per game, which turned a
    # nine-move game into a fifteen-second one.
    #
    # Killing the winner costs nothing: the verdict is already decided, and
    # `finish` below is what settles the evaluation.
    # End both processes, then collect what happened. The order matters: when
    # the game ends, neither player has exited -- each is sitting in
    # `readline()` waiting for a move that will never come. `wait()` on a
    # running process blocks until the sandbox's wall clock kills it, which
    # was 15 seconds per game, so a nine-move game took fifteen seconds.
    #
    # Killing first also makes the collected facts more useful: a player that
    # died on its own is already `nonzero_exit` or `signaled` before the kill
    # lands, and one that was merely idle reports `killed` -- which is the
    # truth, and the difference is worth having in the record.
    for side in ("a", "b"):
        handles[side].kill()

    outcome["players"] = {}
    for side in ("a", "b"):
        outcome["players"][side] = _player_facts(handles[side])

    box.finish(outcome)


main()