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

#: How many players this problem puts on one board.
MAX_PLAYERS = 2

#: Each player's limits, enforced by unisolate inside the sandbox.
#:
#: **`cpuMs` is the thinking time.** It is the resource the statement talks
#: about when it says "10 seconds": CPU actually consumed by the process, so
#: waiting on input costs nothing and a slow machine does not eat into it.
#: Exceeding it kills the process, and the judge reads `cpu_exceeded` from the
#: facts -- the judge does not count time itself.
#:
#: `wallMs` is the internal clock: a per-player hang detector. unisolate
#: counts it from the moment the process is spawned, so a normal game never
#: reaches it -- `cpuMs` fires long before, at a fraction of the time.
#:
#: `memMb` is per player, and the players' total must leave the judge room
#: inside `meta.json`'s `totalMemoryMb`. The whole evaluation shares one
#: cgroup, so a total that the players can consume alone turns "this player
#: used too much" into `mem_killed` -- a failed evaluation that blames nobody.
LIMITS = {"cpuMs": 10_000, "wallMs": 60_000, "memMb": 256, "procLimit": 8}

#: The evaluation's own walls, used by the tests to check the arithmetic in
#: the sandbox documentation:
#:
#:     judge overhead + sum(player wallMs) < evaluation wall clock
#:     sum(player memMb) + judge overhead < evaluation memory total
#:
#: The numbers themselves live in `meta.json` (the platform reads them from
#: there); these two functions just make the relationship testable.
_WALL_FACTOR = 2          # killLimits.wallMs = 2 x estimatedDurationMs (E9)


def _meta() -> dict:
    import os
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "meta.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def total_memory_mb() -> int:
    """The evaluation's memory total, as declared in `meta.json`."""
    return _meta()["totalMemoryMb"]


def evaluation_wall_ms() -> int:
    """The evaluation's wall clock, as the platform derives it."""
    return _WALL_FACTOR * _meta()["estimatedDurationMs"]


MAX_LINE_BYTES = 64

#: How much of a player's stderr goes into the outcome. The platform caps the
#: whole outcome at 1 MB and two players share it.
STDERR_IN_OUTCOME = 2_000

#: How `Facts.status` reads as a reason. All of these are losses for the side
#: they describe -- see the note in `play` about why none of them is a
#: platform violation.
DEATH_REASONS = {
    "cpu_exceeded": "limit:cpu",
    "mem_exceeded": "limit:memory",
    "wall_exceeded": "limit:wall",
    "nonzero_exit": "crashed",
    "signaled": "crashed",
    "internal_error": "crashed",
}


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


def ask(handle, side, opponent_last):
    """Send the opponent's move and read this side's answer.

    Returns (r, c), or None for a pass. Raises Forfeit for anything that ends
    the game badly. Foul detection is not here -- the caller knows the board.

    **There is no clock in this function.** Time is `cpuMs`, enforced by
    unisolate: a process that runs out is killed, and the judge learns why by
    reading its facts. Counting wall-clock time here would charge a player for
    waiting on its own stdin, and for a slow machine, neither of which is
    their code's fault.
    """
    r, c = opponent_last
    try:
        handle.write(f"move {r} {c}\n")
        line = handle.read_line(max_bytes=MAX_LINE_BYTES)
    except Violation as exc:
        # The process is gone. `child_gone` is the normal way to notice a
        # killed player; the judge reads the reason from the facts later.
        raise Forfeit(side, "died", exc.kind) from exc

    if line is None:
        raise Forfeit(side, "died", "closed its output")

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

    Every way a side can lose here is a **loss**, never a platform violation.
    The five legal `result` values include `a_violation` / `b_violation`, and
    settling one freezes the submission and aborts that player's match
    (L22/L25). Running out of CPU, running out of memory, crashing, playing an
    illegal move -- none of those is cheating, and none of them should cost a
    player the rest of the contest.
    """
    white = "b" if black == "a" else "a"
    board = renju.new_board(SIZE)

    history = []            # [[r, c], ...] in play order
    per_side = {side: {"moves": 0} for side in ("a", "b")}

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
            "timing": {side: {"moves": per_side[side]["moves"]}
                       for side in ("a", "b")},
            "board": [["" if cell is None else
                       ("b" if cell == renju.BLACK else "w") for cell in row]
                      for row in board],
        }
        if foul is not None:
            collected["foul"] = foul
        if extra is not None:
            collected.update(extra)
        # Tell both sides the game is over before anyone is killed. This is
        # the last thing `play` does, so a player that wants to flush or print
        # something gets the chance; `_finish_sides` then ends them.
        _notify(handles, result)
        return collected

    while True:
        other = "b" if current == "a" else "a"
        try:
            answer = ask(handles[current], current, last[other])
        except Forfeit as exc:
            return outcome(
                f"{_winner(_loser(exc.side))}_win",
                f"forfeit:{exc.kind}",
                extra={"winner": _loser(exc.side), "loser": exc.side,
                       "detail": exc.detail})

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


def _end_line(result, side):
    """What to tell one side when the game is over.

    Sent to both players before they are killed, so a program that wants to
    clean up or print a final line gets the chance. It does **not** replace
    the kill: `read_line` has no timeout, so waiting for a player to act on
    the notice would let a program that ignores it hold the game open until
    its own wall clock fired.
    """
    if result == "draw":
        return "end draw"
    winner = "a" if result == "a_win" else "b"
    return "end win" if side == winner else "end lose"


def _notify(handles, result):
    """Write `end win|lose|draw` to each side. Best effort.

    A player that already died cannot be told; that is not an error, and the
    kill that follows is a no-op for it.
    """
    for side, handle in handles.items():
        try:
            handle.write(_end_line(result, side) + "\n")
        except Exception:                        # noqa: BLE001
            pass


def _finish_sides(handles):
    """End both processes and return their facts.

    `play` has already told them the game is over (`_notify`). This is the
    part that cannot wait -- see the order note below.

    **Kill before `wait`.** When the game ends, a player that did not lose by
    dying is still sitting in `readline()` waiting for a move that will never
    come. `wait()` on it blocks until the sandbox's wall clock fires --
    measured at 15 seconds per game before this was fixed.

    Killing first also makes the facts more useful: a player that had already
    died on its own reports `cpu_exceeded`, `nonzero_exit` or `signaled`
    before the kill lands, and the difference between "died" and "was killed
    because the game ended" is exactly what the outcome needs to record.
    """
    for handle in handles.values():
        handle.kill()
    return {side: _player_facts(handle) for side, handle in handles.items()}


def _refine_reason(outcome):
    """Fill in *why* a side died, now that the facts are in.

    `play` reports `forfeit:died` -- it only knows the process stopped
    answering, because the reason lives in the sandbox's post-mortem, not in
    the socket. The facts say which limit fired:

        cpu_exceeded    it used its 10 seconds of CPU
        mem_exceeded    it exceeded its own memory limit
        wall_exceeded   it hung without using CPU
        nonzero_exit    it crashed
        signaled        it was killed by a signal nobody here sent
        killed          the judge ended it because the game was over

    **None of these becomes a platform violation.** See the note in `play`.
    The reason is for the record and for the person reading their result.
    """
    loser = outcome.get("loser")
    if loser is None:
        return                                  # a draw: nobody died
    facts = outcome.get("players", {}).get(loser, {})
    status = facts.get("status")
    mapped = DEATH_REASONS.get(status)
    if mapped is None:
        return                                  # "killed" or "ok": play's reason stands
    outcome["reason"] = mapped
    outcome["deathStatus"] = status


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

    outcome["players"] = _finish_sides(handles)

    _refine_reason(outcome)

    box.finish(outcome)




main()