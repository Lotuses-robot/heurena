#!/usr/bin/env python3
"""A basic gomoku player: threat scoring plus a shallow alpha-beta search.

It plays nothing clever. What it does have is the three things that make a
gomoku engine work at all, in the order they matter:

  1. **A threat score per point.** Five, open four, four, open three -- the
     shapes that decide games. A move that makes one is worth far more than a
     move that does not.
  2. **Move ordering.** Alpha-beta explores the first moves first; putting the
     strongest threats at the front is where most of the pruning comes from.
  3. **A clock.** Ten seconds of CPU for the whole game, so each move gets a
     share of what is left rather than a fixed budget.

It does not search deeply enough to play well. Depth 4 with ten candidates per
ply is a few thousand nodes -- enough to see a forced win in two, not enough to
see one in six. That is the point: it is a starting point, not a contender.

As black it also refuses to play an overline, because losing to that is the
first thing a beginner hits.
"""

import sys
import time

SIZE = 15
DIRS = ((0, 1), (1, 0), (1, 1), (1, -1))
EMPTY, ME, OPP = 0, 1, 2

#: Total CPU the judge allows for one side, over the whole game.
CPU_BUDGET = 9.0
#: Never spend more than this on one move, however much time is left.
MOVE_CAP = 0.35
#: How many candidates each ply considers.
WIDTH = 10
#: Hard ceiling on search depth. Time usually cuts it short first.
MAX_DEPTH = 4

WIN = 10_000_000


def read_line():
    line = sys.stdin.readline()
    if not line:
        raise SystemExit(0)
    return line.strip()


def in_board(r, c):
    return 0 <= r < SIZE and 0 <= c < SIZE


def run_score(count, open_ends):
    """How much a run of `count` stones with `open_ends` open ends is worth.

    The gaps between these values matter more than the values: an open four
    must outweigh any collection of threes, or the search trades a win for
    tidy-looking development.
    """
    if count >= 5:
        return WIN
    if open_ends == 0:
        return 0
    return {
        (4, 2): 1_000_000,
        (4, 1): 100_000,
        (3, 2): 50_000,
        (3, 1): 5_000,
        (2, 2): 1_000,
        (2, 1): 100,
        (1, 2): 10,
        (1, 1): 1,
    }.get((count, open_ends), 0)


class Player:
    def __init__(self, colour):
        self.board = [[EMPTY] * SIZE for _ in range(SIZE)]
        self.is_black = colour == "black"
        self.moves = 0
        self.started = time.process_time()

    # ── board ────────────────────────────────────────────────────────────

    def place(self, r, c, stone):
        self.board[r][c] = stone

    def occupied(self):
        for r in range(SIZE):
            for c in range(SIZE):
                if self.board[r][c] != EMPTY:
                    return True
        return False

    def run_through(self, r, c, stone, dr, dc):
        """(length, open ends) of the run through (r, c) in one direction."""
        count = 1
        open_ends = 0
        for sign in (1, -1):
            step = 1
            while True:
                nr, nc = r + dr * step * sign, c + dc * step * sign
                if not in_board(nr, nc):
                    break
                here = self.board[nr][nc]
                if here == stone:
                    count += 1
                    step += 1
                elif here == EMPTY:
                    open_ends += 1
                    break
                else:
                    break
        return count, open_ends

    def point_score(self, r, c, stone):
        """What placing `stone` at (r, c) would create, in every direction."""
        total = 0
        for dr, dc in DIRS:
            total += run_score(*self.run_through(r, c, stone, dr, dc))
        return total

    def would_overline(self, r, c):
        """Black may not make six or more in a row."""
        return any(self.run_through(r, c, ME, dr, dc)[0] >= 6 for dr, dc in DIRS)

    # ── search ───────────────────────────────────────────────────────────

    def evaluate(self):
        """Board score from my side: my shapes minus the opponent's."""
        score = 0
        for dr, dc in DIRS:
            for r in range(SIZE):
                for c in range(SIZE):
                    stone = self.board[r][c]
                    if stone == EMPTY:
                        continue
                    # Count each run once, from its first stone.
                    pr, pc = r - dr, c - dc
                    if in_board(pr, pc) and self.board[pr][pc] == stone:
                        continue
                    count, open_ends = self.run_through(r, c, stone, dr, dc)
                    value = run_score(count, open_ends)
                    score += value if stone == ME else -value
        return score

    def candidates(self, stone):
        """Empty points near a stone, best first.

        Restricting to the neighbourhood is what makes the search affordable:
        a gomoku board is mostly empty and the frontier is a fraction of it.

        **A point where the opponent makes five comes first, always.** Without
        this the ordering is a weighted sum, and a strong attacking move can
        outscore a block that was mandatory. Measured in self-play: black had
        two points to block and chose neither, because its own four looked
        worth more.

        If there are several such points, the position is already lost -- one
        move cannot cover two five-threats -- but returning them all lets the
        caller pick one and at least not lose by the other side's mistake.
        """
        opponent = OPP if stone == ME else ME

        # Winning now beats everything, including blocking: if both sides can
        # make five, the side on move makes it first.
        winners = [(r, c) for r, c in self._nearby()
                   if self.point_score(r, c, stone) >= WIN]
        if winners:
            return winners

        must_block = []
        scored = []
        for r in range(SIZE):
            for c in range(SIZE):
                if self.board[r][c] != EMPTY:
                    continue
                if not self._near_stone(r, c):
                    continue
                attack = self.point_score(r, c, stone)
                defend = self.point_score(r, c, opponent)
                if defend >= WIN:
                    must_block.append((defend, attack, r, c))
                    continue
                scored.append((attack + 1.2 * defend, r, c))

        if must_block:
            must_block.sort(reverse=True)
            return [(r, c) for _, _, r, c in must_block]

        scored.sort(reverse=True)
        return [(r, c) for _, r, c in scored[:WIDTH]]

    def _nearby(self):
        for r in range(SIZE):
            for c in range(SIZE):
                if self.board[r][c] == EMPTY and self._near_stone(r, c):
                    yield r, c

    def _near_stone(self, r, c):
        for dr in range(-2, 3):
            for dc in range(-2, 3):
                nr, nc = r + dr, c + dc
                if in_board(nr, nc) and self.board[nr][nc] != EMPTY:
                    return True
        return False

    def alphabeta(self, depth, alpha, beta, maximising):
        if time.process_time() > self.deadline:
            raise TimeoutError
        if depth == 0:
            return self.evaluate()

        stone = ME if maximising else OPP
        moves = self.candidates(stone)
        if not moves:
            return self.evaluate()

        if maximising:
            best = -WIN * 2
            for r, c in moves:
                # A move that wins is not worth searching further.
                if self.point_score(r, c, ME) >= WIN:
                    return WIN
                self.board[r][c] = ME
                try:
                    value = self.alphabeta(depth - 1, alpha, beta, False)
                finally:
                    self.board[r][c] = EMPTY
                best = max(best, value)
                alpha = max(alpha, best)
                if alpha >= beta:
                    break
            return best
        best = WIN * 2
        for r, c in moves:
            if self.point_score(r, c, OPP) >= WIN:
                return -WIN
            self.board[r][c] = OPP
            try:
                value = self.alphabeta(depth - 1, alpha, beta, True)
            finally:
                self.board[r][c] = EMPTY
            best = min(best, value)
            beta = min(beta, best)
            if alpha >= beta:
                break
        return best

    def choose(self):
        """Pick a move, spending at most the move's share of the CPU budget."""
        if not self.occupied():
            return 7, 7

        remaining = CPU_BUDGET - (time.process_time() - self.started)
        share = max(0.02, min(MOVE_CAP, remaining / max(6, 40 - self.moves)))
        self.deadline = time.process_time() + share

        fallback = None
        for depth in range(1, MAX_DEPTH + 1):
            try:
                best, best_move = -WIN * 2, None
                for r, c in self.candidates(ME):
                    self.board[r][c] = ME
                    try:
                        value = self.alphabeta(depth - 1, -WIN * 2, WIN * 2, False)
                    finally:
                        self.board[r][c] = EMPTY
                    if value > best:
                        best, best_move = value, (r, c)
                if best_move is not None:
                    fallback = best_move
            except TimeoutError:
                # Out of time at this depth; the previous depth's answer is
                # the one to trust.
                break
        return fallback

    # ── main loop ────────────────────────────────────────────────────────

    def run(self):
        header = read_line().split()
        colour = header[1] if len(header) > 1 else "black"
        my_turn = colour == "black"

        while True:
            parts = read_line().split()
            if not parts:
                continue
            if parts[0] == "end":
                return
            if parts[0] == "move":
                r, c = int(parts[1]), int(parts[2])
                if r >= 0:
                    self.place(r, c, OPP)
                my_turn = True
            elif parts[0] == "pass":
                my_turn = True

            if not my_turn:
                continue

            move = self.choose()
            if move is None:
                print("pass", flush=True)
                my_turn = False
                continue

            r, c = move
            # Never make a move that the rules forbid. As white this is a
            # no-op; as black it is the difference between losing to the
            # opponent and losing to the referee.
            if self.is_black and self.would_overline(r, c):
                move = self._first_legal_alternative()
                if move is None:
                    print("pass", flush=True)
                    my_turn = False
                    continue
                r, c = move

            self.place(r, c, ME)
            self.moves += 1
            print(f"move {r} {c}", flush=True)
            my_turn = False

    def _first_legal_alternative(self):
        for r, c in self.candidates(ME):
            if not self.would_overline(r, c):
                return r, c
        return None


def main():
    Player(sys.argv[1] if len(sys.argv) > 1 else "black").run()


if __name__ == "__main__":
    main()