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

import glob
import json
import os
import sys
import time

sys.path.insert(0, ".")

from rpc_client import Sandbox, Violation
import languages
import renju


def _load_player(side):
    """One side's source and its language.

    Dispatch wrote the file as `player_a.<suffix>`, where the suffix is the
    submission's language. Nothing here is told which language a player used;
    the file name is the whole answer.

    **Exactly one match is required.** Two would mean dispatch wrote both a
    `.py` and a `.cpp` for one side, which is a build-up bug -- guessing at it
    would run whichever the glob returned first. Zero means dispatch did not
    ship a player at all.
    """
    matches = sorted(glob.glob(f"player_{side}.*"))
    if len(matches) != 1:
        raise RuntimeError(
            f"expected exactly one file for side {side}, found {matches}")
    name = matches[0]
    with open(name, encoding="utf-8") as f:
        source = f.read()
    return source, languages.for_name(name)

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


SIZE = 11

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
#: **`wallMs` must leave room inside the evaluation's clock**, or it never
#: fires: the outer clock kills the whole evaluation first, and the result is
#: `wall_killed` -- no winner, no verdict, one dispatch wasted -- instead of a
#: clean "this side lost". The arithmetic:
#:
#:     player wallMs + report overhead < 2 x estimatedDurationMs
#:
#: `tests/test_renju_limits.py` asserts it against `meta.json`. This pack has
#: `estimatedDurationMs: 20000`, so the evaluation's clock is 40 s and a
#: player's must be under ~35 s. It used to be 60 s -- copied from the
#: ordinary pack, which has twice the budget -- and the assertion failed when
#: pointed at this pack. 30 s is still 6x `cpuMs`, so an active program hits
#: the CPU limit long before the wall clock.
#:
#: `memMb` is per player, and the players' total must leave the judge room
#: inside `meta.json`'s `totalMemoryMb`. The whole evaluation shares one
#: cgroup, so a total that the players can consume alone turns "this player
#: used too much" into `mem_killed` -- a failed evaluation that blames nobody.
LIMITS = {"cpuMs": 5_000, "wallMs": 30_000, "memMb": 128, "procLimit": 8}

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


#: Files copied into each player's directory besides its own `main.py`.
#:
#: Same rule and the same reason as the ordinary pack: the statement offers
#: `renju.py` for a player to check its own fouls, and dispatch only hands the
#: judge `player_a.py` / `player_b.py`, so the file has to be forwarded.
PLAYER_RESOURCES = ("renju.py",)

MAX_LINE_BYTES = 64

#: How much of a player's stderr goes into the outcome. The platform caps the
#: whole outcome at 1 MB and two players share it.
STDERR_IN_OUTCOME = 2_000

#: How a post-mortem status reads in the outcome's `reason`.
#:
#: This is a **description**, not a verdict: whether the loss is a violation
#: is decided by `_refine` from the fact that the player stopped answering,
#: not from the status. The status only says which way it stopped, which is
#: what a person reads afterwards.
#:
#: `killed` and `ok` are absent on purpose. `killed` means the judge ended the
#: process (it kills both sides when the game is over), and `ok` means it
#: exited cleanly -- neither describes a death during play.
DEATHS = {
    "cpu_exceeded":   "limit:cpu",
    "mem_exceeded":   "limit:memory",
    "wall_exceeded":  "limit:wall",
    "nonzero_exit":   "crashed",
    "signaled":       "crashed",
    "internal_error": "crashed",
}

#: Exit code the compiled-language runner uses for "the build failed".
#:
#: **Only the runner can produce this value.** It exits 2 before `execv`; after
#: a successful build `execv` replaces the runner with the player's program, so
#: the player's own exit codes arrive with the runner gone. Measured
#: 2026-11-25: a good build answered `'42'` and exited 0, a broken one exited 2
#: with g++'s message on stderr, and a program that did `return 3` exited 3.
#:
#: A build failure is a **violation**, not a loss: a program that does not
#: compile cannot play, and leaving it in the pool would cost one evaluation
#: per game until somebody resubmits.
COMPILE_FAILED_EXIT = 2

#: Protocol failures that `play` detects itself, without needing the facts.
#: An unreadable line is the program printing something the protocol does not
#: allow -- broken, not beaten.
PROTOCOL_VIOLATIONS = {"unreadable", "protocol"}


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


#: Phrases a side's outcome produces, as whole facts the platform counts
#: without interpreting (L61).
#:
#: The colour comes from `black`; the outcome from `result`. A pack that
#: wanted a different vocabulary would change this function, not the platform.
#: The platform verdict, from **one side's** point of view.
#:
#: `a_win` is a win for side a and a loss for side b -- mapping both to
#: "win" would tag the loser as a winner, which is the mistake this table
#: exists to make impossible.
_RESULT_WORD = {
    "a_win": ("win", "lose"),
    "b_win": ("lose", "win"),
    "draw": ("draw", "draw"),
    "a_violation": ("violation", "no_contest"),
    "b_violation": ("no_contest", "violation"),
}


def _tags(result, black):
    """`(aTags, bTags)` for one finished game.

    **One compound phrase per side**: `black_win`, `white_lose`. The whole
    fact in one string, which is what the platform counts and what a reader
    sees without combining anything (L61).

    Underscore rather than a space: a tag is a key in a JSON object, and the
    platform's other vocabularies (`five_in_a_row`, `no-contest`) never carry
    whitespace. One spelling rule for everything a judge names.

    `aTags` always describes side a, whatever that side happened to be -- the
    platform credits each list to the player on that side, so a reversed
    orientation would credit the wrong person.
    """
    # `black` is the side that had black stones; the other side had white.
    a_colour = "black" if black == "a" else "white"
    b_colour = "white" if black == "a" else "black"
    a_word, b_word = _RESULT_WORD.get(result, ("unknown", "unknown"))
    return [f"{a_colour}_{a_word}"], [f"{b_colour}_{b_word}"]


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

    last = {"a": (-1, -1), "b": (-1, -1)}
    current = black

    def outcome(result, reason, *, foul=None, extra=None):
        a_tags, b_tags = _tags(result, black)
        snapshot = [["" if cell is None else
                     ("b" if cell == renju.BLACK else "w") for cell in row]
                    for row in board]
        collected = {
            "result": result,
            "reason": reason,
            "black": black,
            "seed": seed,
            # What a viewer needs, bundled by the only component that knows
            # what this game IS. The platform copies `data` verbatim (L57) and
            # never looks inside, so the field list here is this pack's
            # business -- adding one does not change the platform.
            "data": {
                "board": snapshot,
                "moves": history,
                "black": black,
                "timing": {side: {"moves": per_side[side]["moves"]}
                           for side in ("a", "b")},
                # Why the game ended, in the words a player needs. `reason`
                # is the machine-readable name; this is the sentence under it.
                # Both are already computed by `play`; copying them here is
                # what makes them reachable without the platform parsing the
                # judge (L57).
                "endReason": reason,
            },
            "moves": history,
            "timing": {side: {"moves": per_side[side]["moves"]}
                       for side in ("a", "b")},
            "board": snapshot,
            "aTags": a_tags,
            "bTags": b_tags,
        }
        if foul is not None:
            collected["foul"] = foul
            collected["data"]["foul"] = foul
        if extra is not None:
            collected.update(extra)
        # Tell both sides the game is over before anyone is killed. This is
        # the last thing `play` does, so a player that wants to flush or print
        # something gets the chance; `_finish_sides` then ends them.
        _notify(handles, result)
        return collected

    # The opening writes can fail, and that failure means something specific:
    # a player that died before it read a single line. A program with a syntax
    # error is exactly this -- the process exits during import, and the write
    # raises `child_gone`.
    #
    # This was a real bug: the writes sat outside the loop, so the Violation
    # escaped `play` entirely, crashed the judge, and the sandbox reported
    # `judge_crashed` for every game. The platform then had no verdict to
    # settle, created a replacement game, and looped -- 244 failed records in
    # one match before anyone noticed. A dead player is a **loss for that
    # player**, not a judge failure.
    for side in (black, white):
        try:
            handles[side].write(
                f"start {'black' if side == black else 'white'} {seed}\n")
        except Violation as exc:
            return outcome(
                f"{_winner(_loser(side))}_win",
                "forfeit:died",
                extra={"winner": _loser(side), "loser": side,
                       "detail": f"{side} died before the first move: "
                                 f"{exc.kind}"})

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

        stone = renju.BLACK if current == black else renju.WHITE
        # The shape, if any, is computed once and used twice: `evaluate` needs
        # it, and the outcome records it. Asking `foul` here rather than
        # re-deriving it after the verdict keeps the two answers the same by
        # construction. A pure call on an unchanged board, so this costs
        # nothing an extra call would not.
        shape = renju.foul(board, r, c, stone)
        verdict = renju.evaluate(board, r, c, stone)
        if verdict in ("lose_five", "lose_overline", "lose_foul"):
            # Reverse renju: the mover loses. All three are game results, not
            # platform violations -- `current` is not frozen for making five
            # (that is the point of the variant) or for a foul shape.
            reason = {
                "lose_five": "reversed:five",
                "lose_overline": "reversed:overline",
                "lose_foul": "reversed:foul",
            }[verdict]
            extra = {"winner": _loser(current), "loser": current}
            # `foul=` and not `extra["foul"]`: the shape has to land in both
            # places. `outcome()` puts it in `data.foul` (which `view.js`
            # reads and which is the only thing the platform forwards), and
            # alongside it on the outcome itself. Passing it through `extra`
            # alone reached the outcome and stopped there -- the renderer's
            # "判罚" row was silently empty on every foul, and nothing
            # anywhere reported it.
            #
            # `lose_five` has no shape: five is checked before the fouls, and
            # it is not a foul.
            return outcome(f"{_winner(_loser(current))}_win", reason,
                           foul=shape, extra=extra)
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

    **The line does not say who won.** `play` sends it before `_refine` has
    looked at the facts, and `_refine` can still turn the result into a
    violation -- telling a side "you won" and then settling the game as void
    would be worse than telling it nothing.

    `result` is accepted for symmetry with the two callers and is deliberately
    unused.
    """
    return "end"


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


def _refine(outcome):
    """Turn a defeat into the right *kind* of defeat, now that facts are in.

    `play` reports `forfeit:died` when a player's socket goes quiet, and
    `forfeit:unreadable` when it prints something the protocol does not allow.
    Both mean the program could not play the game.

    **A program that cannot play is a violation, and that decision does not
    depend on the post-mortem.** It used to: the facts were consulted for a
    status, and only `nonzero_exit` / `cpu_exceeded` / and friends counted.
    That made the verdict a coin flip, because the judge kills both processes
    when the game ends -- and if the kill lands before unisolate has reaped the
    already-dead process, the status reads `killed` instead of `nonzero_exit`.

    Measured: `kill()` at 0 ms after the child died gives `killed`; at 50 ms
    it gives `nonzero_exit`. Same submission, different verdict.

    `died` is evidence enough on its own: the judge was waiting for an answer
    and the process could not give one. It is not raised when the judge
    itself ends the game, because by then nobody is waiting.

    The facts still go into the outcome -- `deathStatus` and the per-side
    block -- so a person can see *why* it died. They just do not decide the
    verdict.
    """
    loser = outcome.get("loser")
    if loser is None:
        return                                  # a draw: nobody is blamed

    verdict = outcome.get("reason", "")

    if verdict == "forfeit:unreadable":
        _blame(outcome, loser, "protocol:unreadable")
        return

    if verdict != "forfeit:died":
        return                                  # a game result; leave it alone

    facts = outcome.get("players", {}).get(loser, {})
    status = facts.get("status")
    if status is not None:
        outcome["deathStatus"] = status

    # A compiled submission whose build failed exits 2 from the runner. Both
    # halves of the check matter: `signal is None` rules out "killed by a
    # signal, code inherited", and requiring it here is what makes the value
    # unambiguous rather than a convention to remember.
    if facts.get("exitCode") == COMPILE_FAILED_EXIT and facts.get("signal") is None:
        outcome["compileFailed"] = True
        _blame(outcome, loser, "compile_failed")
        return

    # Name the specific cause when the facts have one; `crashed` reads better
    # than a generic word, and a player debugging their submission deserves
    # to know it was the CPU limit and not a segfault.
    reason = DEATHS.get(status, "unresponsive")
    _blame(outcome, loser, reason)


def _blame(outcome, side, reason):
    """Rewrite the verdict so `side` is named as the violator."""
    outcome["result"] = "a_violation" if side == "a" else "b_violation"
    outcome["violator"] = side
    outcome["reason"] = reason


def _annotate_view(outcome):
    """Add the diagnosis a player needs to `outcome["data"]`.

    The outcome already carries everything -- `reason`, `deathStatus`,
    `detail`, and a per-side block with exit codes, CPU and the last lines of
    stderr. What it did not carry was a *small* selection of that for the
    frontend: `data` held the board and nothing about why the game stopped.

    The distinction this keeps: `data` gets the sentence and the counter, not
    the evidence. `detail` names the move or the side; the stderr tail and the
    exit codes stay in `players`, where a person debugging their submission
    can find them by querying the database. A frontend that rendered raw
    stderr would be showing a stack trace to a spectator.

    Absent fields are simply not written, so a pack whose judge predates this
    still produces a valid `data`.
    """
    data = outcome.get("data")
    if not isinstance(data, dict):
        return

    violator = outcome.get("violator")
    if violator is not None:
        data["violator"] = violator
    status = outcome.get("deathStatus")
    if status is not None:
        data["deathStatus"] = status
    detail = outcome.get("detail")
    if detail is not None:
        data["detail"] = detail
    # A build failure is the one violation a player can fix without reading
    # anything else, so it gets its own flag rather than only a reason string
    # the renderer would have to parse.
    if outcome.get("compileFailed"):
        data["compileFailed"] = True


def main():
    with open("heurena.json", encoding="utf-8") as f:
        seed = json.load(f)["seed"]

    # Same seed on every redispatch, so the same side gets black each time --
    # a game must not change shape because it was retried.
    import random
    black = "a" if random.Random(seed).random() < 0.5 else "b"

    box = Sandbox()

    # Each player's source, and the language it is written in. Dispatch names
    # the file after the submission's language (`player_a.py`,
    # `player_b.cpp`), so the suffix is the answer -- this judge never has to
    # be told what language a submission used.
    players = {side: _load_player(side) for side in ("a", "b")}

    # Spawning starts the interpreter; it does not run the player's code yet.
    # So a failure here is the sandbox's -- no free uid, cgroup trouble -- not
    # the player's, and letting it propagate is right: the evaluation is
    # reported as failed and retried, rather than settled against someone who
    # never got to play.
    #
    # A player whose code does not even parse gets *past* this point: the
    # process starts, dies during import, and the first write to it raises.
    # That case is handled in `play`, and it is a loss for that player.
    #
    # **`-E -S`, not `-I`**, for the reason spelled out in the ordinary
    # pack's judge: `-I` removes the script's own directory from `sys.path`,
    # which made the statement's "you may `import renju`" impossible and
    # turned a player who followed it into a frozen submission.
    resource_files = {
        name: open(os.path.join(os.path.dirname(os.path.abspath(__file__)), name),
                   encoding="utf-8").read()
        for name in PLAYER_RESOURCES
    }
    handles = {}
    for side in ("a", "b"):
        source, lang = players[side]
        handles[side] = box.spawn(
            name=side,
            files={**lang.files(source), **resource_files},
            command=lang.command(),
            limits=lang.limits(LIMITS))

    outcome = play(handles, black, seed)

    outcome["players"] = _finish_sides(handles)

    _refine(outcome)

    # Diagnosis is only complete after `_refine`: the death status lives in
    # `players`, and `_refine` is what turns it into a verdict. Add the part
    # a player needs to the viewer bundle now, so `data` stays the single
    # thing the frontend reads (L57) without the platform learning what
    # `deathStatus` or `players` mean.
    _annotate_view(outcome)

    box.finish(outcome)




main()