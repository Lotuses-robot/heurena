"""Advancing matches: promotion, new games, and the frozen ladder.

Called once a second by the scheduler, inside its transaction. Everything here
is derived from state already in the database; nothing waits on anything.

Two counts appear and they are deliberately different:

* `game_index` counts games *created*, so a voided game still takes a number
  and the next one does not collide with it.
* Whether a match is over counts *effective* games, because L26 says ten
  effective games. A voided game does not advance that count.

Mixing them up produces either duplicate indexes or a match that ends two games
early.
"""

from __future__ import annotations

import json
import secrets

from heurena_server.dispatch import record as records
from heurena_server.versus.rules import matchmaking, membership, outcomes

PLAYERS = 2


def run(cur, *, now: str, gate: int, rng=None) -> None:
    """One tick's worth of versus work. The backstop, not the main path.

    Called once a second from the scheduler. It exists so that anything the
    event path missed -- an organiser editing the database, a process that
    died between two statements, a result that never arrived -- is corrected
    within a second. When the events are doing their job this does nothing.

    `gate` is how many matches may run **per problem per track** (v1: 1). A
    queued match only becomes running if its own track has a free slot *and*
    an opponent exists -- the second condition is what stops a lone player from
    holding a slot while waiting for someone to submit. Different problems and
    different tracks do not compete for each other's slots, so they run in
    parallel (L48: the AI track and the human track of one problem are two
    contests, not one).
    """
    rng = rng or _rng()
    _promote(cur, now=now, gate=gate, rng=rng)
    _finish_completed_matches(cur, now=now)
    _start_games(cur, now=now, rng=rng)
    _freeze_ended_tracks(cur, now=now)


def on_result(cur, *, record_id: int, now: str, gate: int, rng=None) -> None:
    """A game's result has been settled. Do what it makes possible, now.

    Called by `dispatch.api.result` right after the kind's handler ran, inside
    the same transaction. Without this the next game waited for the next tick,
    and a real gomoku game finishes in under a second -- so roughly half of a
    ten-game match was spent waiting for the scheduler.

    `record_id` rather than `match_id` because that is what dispatch has. The
    lookup is one indexed read; making `settle.apply` return the match id
    would give that function a second job.

    **Four steps, and the order is load-bearing.** In particular `_promote`
    must come *after* the first `_start_games`, because `_start_games` is what
    aborts a match on a run of failed evaluations -- and aborting is what
    frees the gate. Promote first and the queue's head is examined while the
    doomed match still holds the slot: nothing is promoted, the abort happens
    afterwards, and with no further event that tick the queued match waits
    forever. Probe E4 reproduced exactly that: `alice aborted | bob queued`.

    **The second `_start_games` is not redundant.** A match promoted by step 3
    has no record in flight -- that is what "running, just promoted" means --
    so without step 4 it would sit with no first game until the next tick,
    which is the wait this function exists to remove. Every step is idempotent
    and derived from database state, so a repeated event changes nothing.

    A record with no versus half is ignored rather than raised on: another
    problem type may share the `records` table, and a stale registration must
    not roll back a settlement that already succeeded.
    """
    cur.execute("SELECT match_id FROM versus_records WHERE record_id=?",
                (record_id,))
    row = cur.fetchone()
    if row is None:
        return
    rng = rng or _rng()
    _finish_completed_matches(cur, now=now)
    _start_games(cur, now=now, rng=rng)            # may abort -> frees the gate
    _promote(cur, now=now, gate=gate, rng=rng)     # now the queue can move
    _start_games(cur, now=now, rng=rng)            # the promoted match needs a game


def push_queue(cur, *, now: str, gate: int, rng=None) -> None:
    """The pool or the queue changed. Act on it, now.

    Called by three user endpoints that can make something possible:
    `put_submission` (the pool grew), `post_match` (a new queue entry),
    `delete_match` (the head changed). Without this every one of them waited
    for the next scheduler tick.

    It does both halves, in this order:

      1. `_promote`   -- a queued match with an opponent becomes running
      2. `_start_games` -- a running match with nothing in flight gets a game

    The second is not optional. A promotion alone leaves the match with no
    game, which the tick would start a second later -- so `POST /match` would
    still answer `queued` and the player would still wait, just for a
    different reason. Both calls are idempotent, so running them again from
    the tick changes nothing.

    The gate is per (problem, track), so one busy or lonely track cannot hold
    up another: `_promote` walks the whole queue and starts whatever can
    start. A match that cannot (alone on its track, or its track's slot is
    taken) is skipped, and the matches behind it are still considered.
    """
    rng = rng or _rng()
    _promote(cur, now=now, gate=gate, rng=rng)
    _start_games(cur, now=now, rng=rng)


def _rng():
    # A module-level Random would make tests flaky and replay impossible.
    import random

    return random.Random(secrets.randbits(64))


# ── promotion ────────────────────────────────────────────────────────────────


def _promote(cur, *, now: str, gate: int, rng) -> None:
    """Start every queued match that can start, oldest first.

    **The gate is per (problem, track).** Two matches running on the same track
    would both settle ratings against a snapshot taken before either result
    landed, so a player's score would move by an amount neither Elo calculation
    accounted for. Separate tracks share no pool and no rating, so they run in
    parallel -- one slot each by default (L48). The same argument applies to
    separate problems, which v1 already ran in parallel.

    It therefore loops instead of taking one row. A head that cannot start
    (alone on its track, or its track's slot is full) says nothing about the
    next row, which may be on a different problem or track entirely. Stopping
    at the first row would make a busy track block every other one.

    The order is still `queued_at, id`, so within the matches that *can*
    start, the oldest goes first.
    """
    cur.execute(
        "SELECT id, user_id, problem_id, track FROM matches"
        " WHERE status='queued' ORDER BY queued_at, id"
    )
    for match_id, user_id, problem_id, track in cur.fetchall():
        if _running_count(cur, problem_id, track) >= gate:
            continue

        candidates = _pool(cur, problem_id=problem_id, track=track,
                           exclude=user_id)
        if not candidates:
            # Alone on this track. Stay queued; it costs nothing, because a
            # queued match holds no slot.
            continue
        # Draw once here so a pool that exists but is unreachable is not
        # promoted and then immediately stuck with no game to create.
        if matchmaking.pick_opponent(
                _rating(cur, user_id, problem_id, track), candidates,
                rng) is None:
            continue

        cur.execute(
            "UPDATE matches SET status='running', started_at=?"
            " WHERE id=? AND status='queued'",
            (now, match_id),
        )


def _running_count(cur, problem_id: str, track: str) -> int:
    cur.execute(
        "SELECT COUNT(*) FROM matches"
        " WHERE status='running' AND problem_id=? AND track=?",
        (problem_id, track),
    )
    return cur.fetchone()[0]


# ── finishing matches ────────────────────────────────────────────────────────


def _finish_completed_matches(cur, *, now: str) -> None:
    """A running match with ten effective games is over.

    This lives here rather than in settle because it has to be true regardless
    of *how* the tenth game finished. Settling is one way a game ends; a
    repaired record or a manually finished one is another, and neither would go
    through settle. Called every second, this covers all of them.

    Effective games, not games created: a voided game does not count (L26).
    """
    cur.execute(
        f"""
        SELECT m.id FROM matches m
         WHERE m.status = 'running'
           AND (SELECT COUNT(*) FROM versus_records v
                  JOIN records r ON r.id = v.record_id
                 WHERE v.match_id = m.id
                   AND r.state = 'finished'
                   AND {outcomes.effective_game_sql('v.verdict')})
               >= m.games_target
        """
    )
    for (match_id,) in cur.fetchall():
        cur.execute(
            "UPDATE matches SET status='finished', finished_at=?"
            " WHERE id=? AND status='running'",
            (now, match_id),
        )


# ── starting games ───────────────────────────────────────────────────────────


#: How many games in a row may fail before the match is given up on.
#:
#: A failed evaluation produces no verdict, so it does not count toward
#: `games_target` -- a match whose every game fails would otherwise create a
#: replacement once a second, forever. Observed in practice: a player submitted
#: `.` (a syntax error), the judge crashed on every game, and one match
#: accumulated 244 failed records before anyone looked.
#:
#: Three is enough to rule out a transient sandbox problem and short enough
#: that a broken submission stops costing the platform work quickly.
MAX_CONSECUTIVE_FAILURES = 3


def _start_games(cur, *, now: str, rng) -> None:
    cur.execute(
        "SELECT m.id, m.user_id, m.problem_id, m.track FROM matches m"
        " WHERE m.status='running'"
        "   AND NOT EXISTS ("
        "     SELECT 1 FROM versus_records v JOIN records r ON r.id=v.record_id"
        "      WHERE v.match_id=m.id AND r.state IN ('created','dispatched'))"
    )
    for match_id, user_id, problem_id, track in cur.fetchall():
        streak = _failure_streak(cur, match_id)
        if streak >= MAX_CONSECUTIVE_FAILURES:
            # Stop making new games. The match is left `aborted` with a reason
            # an operator can read, rather than spinning.
            cur.execute(
                "UPDATE matches SET status='aborted', finished_at=?,"
                " end_reason='repeated_failure'"
                " WHERE id=? AND status='running'",
                (now, match_id),
            )
            continue
        _start_one(cur, match_id=match_id, user_id=user_id,
                   problem_id=problem_id, track=track, now=now, rng=rng)


def _failure_streak(cur, match_id: int) -> int:
    """How many of this match's most recent finished games had no verdict.

    A failed evaluation leaves `outcome` NULL, so "no verdict" is exactly
    "failed, and nobody won or lost". Counted from the newest backwards, so a
    match that fails, wins, fails is not in a streak.
    """
    cur.execute(
        "SELECT v.outcome FROM versus_records v"
        " JOIN records r ON r.id = v.record_id"
        " WHERE v.match_id = ? AND r.state = 'finished'"
        " ORDER BY v.record_id DESC",
        (match_id,),
    )
    streak = 0
    for (outcome,) in cur.fetchall():
        if outcome is not None:
            break
        streak += 1
    return streak


def _start_one(cur, *, match_id, user_id, problem_id, track, now, rng) -> None:
    candidates = _pool(cur, problem_id=problem_id, track=track, exclude=user_id)
    opponent = matchmaking.pick_opponent(
        _rating(cur, user_id, problem_id, track), candidates, rng
    )
    if opponent is None:
        # Opponents vanished mid-match. The match stays running and holds the
        # gate -- that is a management problem (L20), not something to paper
        # over by ending the match early.
        return

    submission_a, language_a = _active_submission(
        cur, user_id, problem_id, track)
    submission_b, language_b = _active_submission(
        cur, opponent.user_id, problem_id, track)
    game_index = _next_game_index(cur, match_id)

    record_id = records.create(
        cur,
        problem_id=problem_id,
        seed=secrets.token_hex(16),
        # A reference, not the code (L63). `versus_api.resolve_files` turns
        # this into the real file map at dispatch time. The **name** carries
        # the language, so the judge can tell what it is running without the
        # dispatch layer knowing what a language is.
        files={
            _player_filename("a", language_a): {"submissionId": submission_a},
            _player_filename("b", language_b): {"submissionId": submission_b},
        },
        players=PLAYERS,
        now=now,
    )
    cur.execute(
        "INSERT INTO versus_records"
        " (record_id, match_id, game_index, player_a, player_b,"
        "  submission_a, submission_b)"
        " VALUES (?,?,?,?,?,?,?)",
        (record_id, match_id, game_index, user_id, opponent.user_id,
         submission_a, submission_b),
    )


def _next_game_index(cur, match_id: int) -> int:
    cur.execute(
        "SELECT COUNT(*) FROM versus_records WHERE match_id=?", (match_id,)
    )
    return cur.fetchone()[0] + 1


# ── snapshots ────────────────────────────────────────────────────────────────


def _freeze_ended_tracks(cur, *, now: str) -> None:
    """Copy the ladder for every track whose problem end time has passed.

    Membership is "played an effective game on this problem in this track",
    read off `versus_records`' two side columns joined through the match --
    the same rule `store.live_ladder` uses. It must be the same rule: the
    snapshot is what the standings become at the end (L14), so any
    disagreement between the two makes the ladder jump at the one moment it is
    the final answer.

    An earlier version asked "did this user own a match on this problem",
    which is a different question: a player who never queued but was drawn
    into someone else's match played every game and was still dropped. Probe E
    found it against a live server; the test is
    `test_an_opponent_only_player_is_frozen`.

    **A frozen player is not copied** (L46), per track (L48): being frozen on
    the human track does not remove your AI-track row, and vice versa. The
    snapshot is a photograph of the moment the problem ended; whatever happens
    afterwards does not touch it. That asymmetry with the live ladder is the
    point of freezing.

    **Tracks are frozen independently.** The loop walks `(problem, track)`
    pairs, not problems, so one track stuck without a snapshot (everyone
    frozen -- L46's accepted limitation) does not stop another track from
    freezing.
    """
    cur.execute(
        "SELECT p.id, p.tracks FROM problems p WHERE p.ends_at < ?",
        (now,),
    )
    for problem_id, _tracks_json in cur.fetchall():
        freeze_problem(cur, problem_id=problem_id, now=now)


def freeze_problem(cur, *, problem_id: str, now: str) -> None:
    """Freeze every track of one problem that does not have a snapshot yet.

    Split out of `_freeze_ended_tracks` so the end-time event can call it for
    exactly one problem. The scheduled scan still exists for the case where a
    problem's end time passed while the server was down and `load_all` has not
    re-registered it yet -- see the note in `_freeze_ended_tracks`.

    Idempotent: a track that already has a snapshot is skipped. That is what
    makes a crash between two tracks safe to retry.
    """
    cur.execute("SELECT tracks FROM problems WHERE id=?", (problem_id,))
    row = cur.fetchone()
    if row is None:
        return
    for track in _track_ids(row[0]):
        cur.execute(
            "SELECT 1 FROM rating_snapshots"
            " WHERE problem_id=? AND track=? LIMIT 1",
            (problem_id, track),
        )
        if cur.fetchone() is not None:
            continue
        _freeze_track(cur, problem_id=problem_id, track=track, now=now)


def _freeze_track(cur, *, problem_id: str, track: str, now: str) -> None:
    cur.execute(
        f"""
        INSERT INTO rating_snapshots
            (problem_id, user_id, track, rating, rank,
             wins, losses, draws, forfeits, matches_played,
             last_game_at, last_submit_at,
             submission_id, code_hash, language, cur_wins, cur_losses,
             cur_draws, frozen_at)
        SELECT :problem_id, r.user_id, r.track, r.value,
               ROW_NUMBER() OVER (ORDER BY r.value DESC, r.user_id),
               COALESCE(tot.wins, 0),
               COALESCE(tot.losses, 0),
               COALESCE(tot.draws, 0),
               COALESCE(tot.forfeits, 0),
               {membership.matches_played_sql()},
               tot.last_game,
               {membership.last_submit_sql()},
               cur.id, cur.code_hash, cur.language,
               COALESCE(cur.wins, 0), COALESCE(cur.losses, 0),
               COALESCE(cur.draws, 0),
               :now
          FROM ratings r
          LEFT JOIN ({membership.record_totals_sql()}) tot
                 ON tot.user_id = r.user_id
          LEFT JOIN (
                SELECT s.user_id, s.id, s.code_hash, s.language,
                       SUM(CASE WHEN st.tag='win'  THEN st.count END) AS wins,
                       SUM(CASE WHEN st.tag='loss' THEN st.count END) AS losses,
                       SUM(CASE WHEN st.tag='draw' THEN st.count END) AS draws
                  FROM submissions s
                  LEFT JOIN submission_stats st ON st.submission_id = s.id
                 WHERE s.problem_id = :problem_id
                   AND s.track = :track AND s.is_active = 1
                 GROUP BY s.user_id, s.id
               ) cur ON cur.user_id = r.user_id
         WHERE r.problem_id = :problem_id AND r.track = :track
           AND {membership.not_frozen_sql()}
           AND {membership.in_pool_sql()}
        """,
        {"now": now, "problem_id": problem_id, "track": track,
         "tot_problem": problem_id, "tot_track": track},
    )

    # `code_hash` cannot be computed in SQL. Fill it for the rows just
    # frozen -- a handful per track, and the code is read once each.
    _fill_snapshot_hashes(cur, problem_id=problem_id, track=track)


def _fill_snapshot_hashes(cur, *, problem_id: str, track: str) -> None:
    """Give freshly frozen snapshot rows their program's digest (L64).

    **Only rows frozen before v10 need this.** Since v10 the INSERT selects
    `s.code_hash` from `submissions` directly -- the digest is a stored column
    now (v8), so SQL can copy it and the second pass is not needed for new
    snapshots. It stays because an old database has snapshot rows whose digest
    was written as a literal NULL.

    The bug this documents: between `f3b0d4e` and v10 the inner SELECT said
    `NULL AS code_hash`, so *every* frozen ladder reported `codeHash: null`.
    Nothing asserted it. The pass below repaired them at the next freeze, but
    a track that never froze again kept the nulls.
    """
    cur.execute(
        "SELECT s.submission_id, sub.code_hash, sub.language"
        "  FROM rating_snapshots s"
        "  JOIN submissions sub ON sub.id = s.submission_id"
        " WHERE s.problem_id=? AND s.track=?"
        "   AND (s.code_hash IS NULL OR s.language IS NULL)",
        (problem_id, track),
    )
    for submission_id, digest, language in cur.fetchall():
        cur.execute(
            "UPDATE rating_snapshots SET code_hash=?, language=?"
            " WHERE problem_id=? AND track=? AND submission_id=?",
            (digest, language, problem_id, track, submission_id),
        )


def _track_ids(tracks_json: str) -> list[str]:
    """The track ids a problem declared, tolerating a hand-edited value.

    `problems.tracks` is written by the loader from a validated pack, so this
    should never see anything odd. L31 permits editing the database directly,
    though, and a malformed value must not take the whole tick down with it --
    the scheduler step that failed would then never freeze anything again.
    """
    try:
        value = json.loads(tracks_json)
        return [item["id"] for item in value if isinstance(item.get("id"), str)]
    except (TypeError, ValueError, KeyError, AttributeError):
        return ["main"]


# ── helpers ──────────────────────────────────────────────────────────────────


def _pool(cur, *, problem_id: str, track: str,
          exclude: int) -> list[matchmaking.Candidate]:
    """Active, unfrozen submissions on this track, other than `exclude`.

    L37's pool is per problem *and* per track (L48): a player who only
    submitted for the human track is not an AI-track opponent.
    """
    cur.execute(
        "SELECT s.user_id, r.value, s.submitted_at FROM submissions s"
        " JOIN ratings r ON r.user_id=s.user_id AND r.problem_id=s.problem_id"
        "                 AND r.track=s.track"
        " WHERE s.problem_id=? AND s.track=? AND s.is_active=1"
        "   AND s.frozen_at IS NULL"
        "   AND s.user_id<>? ORDER BY s.submitted_at, s.user_id",
        (problem_id, track, exclude),
    )
    return [
        matchmaking.Candidate(user_id=uid, rating=rating, submitted_at=at)
        for uid, rating, at in cur.fetchall()
    ]


def _rating(cur, user_id: int, problem_id: str, track: str) -> int:
    cur.execute(
        "SELECT value FROM ratings"
        " WHERE user_id=? AND problem_id=? AND track=?",
        (user_id, problem_id, track),
    )
    row = cur.fetchone()
    # Every submission creates a rating row, so a missing one means the account
    # has no active submission -- a bug upstream, not a normal empty case.
    if row is None:
        raise KeyError(
            f"no rating for user {user_id} on {problem_id}/{track}"
        )
    return row[0]


def _active_submission(cur, user_id: int, problem_id: str,
                       track: str) -> tuple[int, str]:
    """The id of this player's fighting code on this track, and its language.

    The **id**, not the code: `records.files` stores a reference and the code
    is read back at dispatch time (L63). Submissions are never deleted, so the
    row a game was created from is still there when the game runs -- even if
    the player resubmitted in between, which is exactly the case the old
    copy-every-game approach was paying 121 MB for.

    The language comes along because the file name is how it reaches the
    judge: `dispatch/` must not import `versus/` (module split §五), so it
    cannot look a submission up, and the record's `files` map is the only
    channel it reads. Naming the file `player_a.cpp` puts the language there
    without adding a field to the dispatch envelope.
    """
    cur.execute(
        "SELECT id, language FROM submissions"
        " WHERE user_id=? AND problem_id=? AND track=? AND is_active=1",
        (user_id, problem_id, track),
    )
    row = cur.fetchone()
    if row is None:
        raise KeyError(f"no active submission for user {user_id} on {problem_id}")
    return row[0], row[1]


#: What the server appends to `player_a`/`player_b`. A language's file name is
#: part of its identity on the wire, so it lives beside the names the server
#: already validates rather than being derived from the string by regex.
SUFFIX = {"python": ".py", "cpp": ".cpp", "c": ".c"}


def _player_filename(side: str, language: str) -> str:
    try:
        suffix = SUFFIX[language]
    except KeyError:
        # The submission's language passed `languages.validate` when it was
        # stored, so this means the two lists drifted apart. Failing the match
        # is better than guessing: a wrong suffix runs the file through the
        # wrong interpreter and reports unrelated syntax errors.
        raise KeyError(
            f"no filename suffix for language {language!r}; "
            f"SUFFIX has {sorted(SUFFIX)} -- update it beside "
            f"versus/rules/languages.py") from None
    return f"player_{side}{suffix}"