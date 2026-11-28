"""
Reverse renju rules (misère): the player who completes five **loses**.

This module is a copy of the ordinary pack's `renju.py`, with three changes:

1. `evaluate` reports a five as a loss for the mover (`lose_five`) instead of
   a win. Six-plus is `lose_overline`, likewise a loss.
2. `foul` applies the three-three / four-four / overline shapes to **both
   colours**. The ordinary pack applies them to black only, which is standard
   renju; this variant binds both players.
3. The board is still whatever the judge passes in (`new_board(size)`); this
   variant uses 11x11.

Everything else -- hole detection, the open-four construction, the ordering
of "five before fouls" -- is shared with the ordinary pack. Keep the two files
in step if you fix a bug in one; they are separate copies on purpose, because
a pack must be self-contained (the sandbox runs the judge out of the pack
directory).

**Why the ordering still matters.** A move that makes five is decided by that
fact. In standard renju it wins even when it also makes a foul; here it loses
either way, but the recorded `reason` differs, and that is what a player reads.
"""

from __future__ import annotations

BLACK = "black"
WHITE = "white"

#: Directions: horizontal, vertical, and the two diagonals.
DIRECTIONS = ((0, 1), (1, 0), (1, 1), (1, -1))


def in_board(board, r: int, c: int) -> bool:
    return 0 <= r < len(board) and 0 <= c < len(board[0])


def new_board(size: int = 15) -> list[list[str | None]]:
    return [[None] * size for _ in range(size)]


def _line(board, r: int, c: int, dr: int, dc: int, stone: str) -> str:
    """The stones along one direction through (r, c), as a string.

    `.` empty, `x` this stone, `o` the other stone. Includes (r, c) itself.
    Reads outward from (r, c) in both directions, so the result is centred on
    the move -- which is what every test here needs.
    """
    other = WHITE if stone == BLACK else BLACK
    out = []
    step = -1
    while True:
        rr, cc = r + dr * step, c + dc * step
        if not in_board(board, rr, cc):
            break
        out.append("." if board[rr][cc] is None else
                   ("x" if board[rr][cc] == stone else "o"))
        step -= 1
    out.reverse()
    centre = len(out)
    out.append("x")                       # (r, c) holds `stone` at call time
    step = 1
    while True:
        rr, cc = r + dr * step, c + dc * step
        if not in_board(board, rr, cc):
            break
        out.append("." if board[rr][cc] is None else
                   ("x" if board[rr][cc] == stone else "o"))
        step += 1
    return "".join(out), centre


def _run_through(line: str, centre: int) -> int:
    """Length of the maximal same-stone run containing `centre`."""
    count = 1
    i = centre - 1
    while i >= 0 and line[i] == "x":
        count += 1
        i -= 1
    i = centre + 1
    while i < len(line) and line[i] == "x":
        count += 1
        i += 1
    return count


def five_length(board, r: int, c: int) -> int:
    """The longest run through (r, c) in any direction, 1 if isolated."""
    stone = board[r][c]
    if stone is None:
        return 0
    longest = 0
    for dr, dc in DIRECTIONS:
        line, centre = _line(board, r, c, dr, dc, stone)
        longest = max(longest, _run_through(line, centre))
    return longest


def makes_five(board, r: int, c: int) -> bool:
    """Exactly five in a row through (r, c). A win for either colour."""
    return five_length(board, r, c) == 5


def makes_overline(board, r: int, c: int) -> bool:
    """Six or more in a row through (r, c)."""
    return five_length(board, r, c) >= 6


# ── foul detection ───────────────────────────────────────────────────────────
#
# The shapes below are counted from the move's point of view. Every count is
# "how many distinct lines through (r, c) contain this shape". For four-four
# and three-three the standard renju definition counts distinct *lines*, so
# two fours in the same direction count once -- which cannot actually happen
# for a single point, but stating it keeps the loop honest.


def _counts_as_four(line: str, centre: int) -> bool:
    """Whether the move at `centre` lies in a shape that becomes five in one.

    A four is a shape where **one more stone makes exactly five**. That is the
    definition, and it is tested by construction rather than by matching
    window patterns: for every empty point within reach, place a stone and ask
    whether the run through it is exactly five.

    Testing the window alone is not enough. A window of "four of mine plus one
    empty" also matches shapes where filling that empty makes **six** -- an
    overline, which is not a five and is an illegal move rather than a way to
    finish a four. Two such shapes in different directions were then counted
    as a `four_four` foul on a move with no foul in it.

    Construction gets the distinction for free: `_run_through` counts the run
    that would actually exist, so five and six cannot be confused.

    `centre` is the move under test, and only a completion whose five covers
    `centre` counts -- a five that does not include the move is somebody
    else's four.
    """
    n = len(line)
    for gap in range(n):
        if line[gap] != ".":
            continue
        # The completing stone must sit within 4 of the move, or the five it
        # makes cannot reach the move at all.
        if abs(gap - centre) > 4:
            continue
        filled = line[:gap] + "x" + line[gap + 1:]
        run = _run_through(filled, gap)
        if run != 5:
            continue
        # The run must contain the move under test: a five that does not
        # include `centre` is somebody else's four.
        lo = gap
        while lo > 0 and filled[lo - 1] == "x":
            lo -= 1
        hi = gap
        while hi + 1 < n and filled[hi + 1] == "x":
            hi += 1
        if lo <= centre <= hi:
            return True
    return False


def _counts_as_open_three(board, r: int, c: int, dr: int, dc: int,
                          stone: str) -> bool:
    """Whether the move at (r, c) lies in an open three along one direction.

    Tested by construction rather than by pattern: for every empty point that
    is five-or-fewer away along this line, place a stone there and ask whether
    the result is an *open four* -- a straight line of five with four of this
    stone and one empty, **open at both ends** so the opponent cannot block it
    with a single move.

    The alternative -- matching `.xxx.` and friends -- needs a separate pattern
    for each gap position and is easy to get subtly wrong (the `.x.xx.` split
    three, the `x.xxx.` where one end is blocked). Building the shape gets all
    of them from one definition.

    A three that is blocked at one end (`.xxx.` with a stone on one side) makes
    a four that can only make five in one place: that is a "closed three", not
    a foul, and the open-four test rejects it.

    The move itself is already on the board -- `foul` is called with it placed
    -- so this only ever places *candidate* stones, and restores them.
    """
    for step in range(-4, 5):
        if step == 0:
            continue
        rr, cc = r + dr * step, c + dc * step
        if not in_board(board, rr, cc) or board[rr][cc] is not None:
            continue
        board[rr][cc] = stone
        try:
            if _makes_open_four(board, rr, cc, dr, dc, stone):
                return True
        finally:
            board[rr][cc] = None
    return False


def _makes_open_four(board, r: int, c: int, dr: int, dc: int,
                     stone: str) -> bool:
    """A five-point window of this stone with one gap, open at both ends."""
    line, centre = _line(board, r, c, dr, dc, stone)
    n = len(line)
    for start in range(max(0, centre - 4), min(centre, n - 5) + 1):
        window = line[start:start + 5]
        if window.count("x") != 4 or window.count(".") != 1:
            continue
        # Open at both ends means the two points just outside the window are
        # **empty**. The board edge is a block, not an empty point: a four
        # hugging the edge has only one completing point, which is a closed
        # four by definition and cannot become five in two ways.
        #
        # This used to read `before < 0 or line[before] == "."`, treating
        # off-board as empty. The consequence was not confined to fours: a
        # three along the edge became an "open" three, so a move that made two
        # edge threes was called `three_three` -- a foul on a legal move, and
        # an immediate loss in renju.
        #
        # Earlier still it read `line[before] != "x"`, which also accepted an
        # opponent stone. A four blocked at one end was counted as open, so a
        # shape that could never make five was reported as an open three --
        # a double-three was called on a position with no foul in it. Found on
        # record 1340.
        before = start - 1
        after = start + 5
        left_ok = before >= 0 and line[before] == "."
        right_ok = after < n and line[after] == "."
        if left_ok and right_ok:
            return True
    return False


def _counts_as_four_at(board, r: int, c: int, dr: int, dc: int,
                       stone: str) -> bool:
    """Whether one direction through (r, c) holds a four."""
    # Build the line with the move already placed, without mutating `board`:
    # _line treats (r, c) as `stone` unconditionally.
    line, centre = _line(board, r, c, dr, dc, stone)
    return _counts_as_four(line, centre)


def foul(board, r: int, c: int, stone: str) -> str | None:
    """Which foul (r, c) commits for `stone`, or None.

    Assumes the board already holds `stone` at (r, c). Returns one of
    `"overline"`, `"four_four"`, `"three_three"`, or None.

    **Both colours are checked here.** Standard renju applies these shapes to
    black only, which is the asymmetry the ordinary gomoku pack implements.
    This module is the reverse-renju variant's rules, where both players are
    bound by them -- see the module docstring.

    **It does not check for five.** The caller decides what five means (in
    this variant it loses), and `evaluate` below is the one place that orders
    the two checks.
    """
    # Overline is checked in **every** direction, then the fours and threes.
    #
    # An earlier version ran this check once, on `_line(board, r, c, 0, 1)`,
    # which is the horizontal only -- so a vertical or diagonal six went
    # unpunished. `_line` grows in both directions from the point, so the
    # horizontal case was right; the other three were simply never asked.
    # `makes_overline` below is the direction-agnostic form and the one the
    # ordinary pack's white win already used.
    if makes_overline(board, r, c):
        return "overline"

    fours = 0
    threes = 0
    for dr, dc in DIRECTIONS:
        if _counts_as_four_at(board, r, c, dr, dc, stone):
            fours += 1
        if _counts_as_open_three(board, r, c, dr, dc, stone):
            threes += 1
    if fours >= 2:
        return "four_four"
    if threes >= 2:
        return "three_three"
    return None


def evaluate(board, r: int, c: int, stone: str) -> str | None:
    """What placing `stone` at (r, c) means for the game.

    **This is the reverse variant: making five loses** (misère renju). The
    player who completes five in a row has lost; the opponent wins. That is
    the whole difference from the ordinary pack, plus both colours being bound
    by the foul shapes.

    Returns None for "play on", or one of:

        "lose_five"    -- this move completed five; `stone` loses
        "lose_overline"-- this move completed six or more; `stone` loses
        "lose_foul"    -- this move made a foul shape; `stone` loses

    All three are **game results, not violations**: losing by playing well (or
    by making a forbidden shape) is a rule of the game, so the submission is
    not frozen. The caller maps all three to the opponent's win.

    **Order matters.** Five is checked before the fouls, exactly as in
    standard renju -- a move that makes five is decided by that fact, not by
    whatever other shape it also happens to complete. Under misère the
    ordering changes nothing about *who* loses, but it does change the reason
    recorded, and the reason is what a player reads afterwards.
    """
    if makes_five(board, r, c):
        return "lose_five"
    which = foul(board, r, c, stone)
    if which == "overline":
        return "lose_overline"
    if which is not None:
        return "lose_foul"
    return None
