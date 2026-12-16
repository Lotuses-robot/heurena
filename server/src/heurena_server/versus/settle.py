"""What a versus game's result means, and what it changes.

Called by the `/result` route after `dispatch.record.finish` has already
confirmed the key is this dispatch's current one. `record_id` is therefore
known to be valid -- this module never has to ask whether a key is real, and
never has to decide what HTTP status an invalid key deserves.

The whole of `apply` runs inside the caller's transaction. That is not
optional: `finish` has already flipped the record to 'finished', and if the
rating update did not land in the same transaction there would be no second
chance to fix it.

**Settling does not decide when a match is over.** That belongs to
`advance.run`, which sees every match once a second. Putting it here as well
would mean two places can end a match, and the one that is not running -- a
manually finished record, a repair script -- would leave the match stuck.
"""

from __future__ import annotations

from heurena_server.dispatch import record as records
from heurena_server.versus.rules import elo, outcomes


def apply(cur, *, record_id: int, outcome: dict, now: str) -> None:
    """Settle one game. Raises if the record or the outcome is not usable.

    Raises ValueError for an outcome that fails the contract, and KeyError if
    the record has no versus half. Both mean the caller skipped a check; the
    route only gets here after `finish` returned ok and the payload was
    validated as a JSON object.
    """
    cur.execute(
        "SELECT match_id, player_a, player_b, outcome, submission_a, submission_b"
        " FROM versus_records WHERE record_id=?",
        (record_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise KeyError(f"record {record_id} has no versus half")
    (match_id, player_a, player_b, _previous_outcome,
     submission_a, submission_b) = row

    if outcomes.is_evaluation_failed(outcome):
        return

    # Step 2 of §4.5, and it cannot be skipped: a match can be aborted or
    # cancelled while one of its games is in flight. That game's result is still
    # stored, for diagnosis, but it must not touch anybody's rating -- the match
    # is no longer being settled on results.
    #
    # Unreachable in normal play (a cancel only happens while queued, when no
    # game exists; an abort happens in the same transaction that settles the
    # offending game). It is reachable when the organiser edits the database
    # directly, which L12/L31 permits, and that is exactly when a silent rating
    # change would be hardest to explain.
    cur.execute("SELECT status FROM matches WHERE id=?", (match_id,))
    if cur.fetchone()[0] not in ("running", "finished"):
        cur.execute(
            "UPDATE versus_records SET outcome=? WHERE record_id=?",
            (_encode(outcome), record_id),
        )
        return

    _, verdict = outcomes.parse_outcome(outcome)

    cur.execute(
        "UPDATE versus_records SET outcome=? WHERE record_id=?",
        (_encode(outcome), record_id),
    )

    # Counts are credited before the verdict branches, and on purpose: a
    # voided game moves nobody's rating, but "this program was in a game that
    # ended this way" is still a fact about the program (L64).
    _credit_stats(cur, record_id=record_id, verdict=verdict,
                  submission_a=submission_a, submission_b=submission_b)

    if outcomes.is_violation(verdict):
        _void(cur, record_id=record_id, verdict=verdict, match_id=match_id,
              player_a=player_a, player_b=player_b, now=now)
    else:
        _score(cur, record_id=record_id, verdict=verdict, match_id=match_id,
               player_a=player_a, player_b=player_b, now=now)


#: The platform's outcome words, as they are counted per submission.
#:
#: Independent of the pack's words (`black_win`, ...): `win` answers "did this
#: program win", `black_win` answers "did this program win as black". Both are
#: recorded, neither is derived from the other (L64).
#: `a_violation` means **side a** violated, so a gets `violation` and b gets
#: `no_contest`. The judge's `aTags` say the same thing in the pack's words
#: (`black_violation` / `white_no_contest`); this table is the platform's
#: vocabulary and the two must agree.
OUTCOME_WORDS = {
    "a_win": ("win", "loss"),
    "b_win": ("loss", "win"),
    "draw": ("draw", "draw"),
    "a_violation": ("violation", "no_contest"),
    "b_violation": ("no_contest", "violation"),
}


def _credit_stats(cur, *, record_id: int, verdict: str,
                  submission_a: int | None, submission_b: int | None) -> None:
    """Add one to every word each side earned, keyed by submission.

    **Both vocabularies go in**: the platform's four outcome words, and the
    pack's tags from the outcome. A submission's record is the sum of what
    happened to it, in every vocabulary the platform understands.

    The submission ids may be NULL -- a record written before L64 has none.
    Such a game is skipped rather than guessed: attributing it to a
    submission the platform cannot name would corrupt both totals.
    """
    if submission_a is None or submission_b is None:
        return

    a_word, b_word = OUTCOME_WORDS[verdict]
    words = [(submission_a, a_word), (submission_b, b_word)]

    cur.execute("SELECT outcome FROM versus_records WHERE record_id=?",
                (record_id,))
    import json
    raw = cur.fetchone()[0]
    if raw:
        outcome = json.loads(raw)
        for side, submission in (("aTags", submission_a),
                                 ("bTags", submission_b)):
            for tag in outcome.get(side) or ():
                words.append((submission, tag))

    for submission_id, tag in words:
        cur.execute(
            "INSERT INTO submission_stats (submission_id, tag, count)"
            " VALUES (?,?,1)"
            " ON CONFLICT(submission_id, tag) DO UPDATE SET count = count + 1",
            (submission_id, tag),
        )


def _encode(outcome: dict) -> str:
    import json

    return json.dumps(outcome, ensure_ascii=False)


def _ratings(cur, problem_id: str, track: str,
             player_a: int, player_b: int) -> tuple[int, int]:
    def value(user_id):
        cur.execute(
            "SELECT value FROM ratings"
            " WHERE user_id=? AND problem_id=? AND track=?",
            (user_id, problem_id, track),
        )
        row = cur.fetchone()
        if row is None:
            # Every submission creates one, so a missing row means the account
            # got into a game without submitting. Loud is right.
            raise KeyError(
                f"no rating for user {user_id} on {problem_id}/{track}")
        return row[0]

    return value(player_a), value(player_b)


def _track_of(cur, match_id: int) -> tuple[str, str]:
    """The match's problem and track -- what every write here is scoped to."""
    cur.execute("SELECT problem_id, track FROM matches WHERE id=?", (match_id,))
    return cur.fetchone()


def _score(cur, *, record_id, verdict, match_id, player_a, player_b, now) -> None:
    problem_id, track = _track_of(cur, match_id)
    a_before, b_before = _ratings(cur, problem_id, track, player_a, player_b)
    a_after, b_after = elo.new_ratings(a_before, b_before, verdict)

    for user_id, value in ((player_a, a_after), (player_b, b_after)):
        cur.execute(
            "UPDATE ratings SET value=?, updated_at=?"
            " WHERE user_id=? AND problem_id=? AND track=?",
            (value, now, user_id, problem_id, track),
        )

    cur.execute(
        "UPDATE versus_records SET rating_a_before=?, rating_a_after=?,"
        " rating_b_before=?, rating_b_after=? WHERE record_id=?",
        (a_before, a_after, b_before, b_after, record_id),
    )


def _void(cur, *, record_id, verdict, match_id, player_a, player_b, now) -> None:
    """A violation freezes the violator and stops *their* match.

    Two cases, and the difference is who owns the match this game belongs to:

    * **The owner broke the rules** (`player_a`). The game's own match is
      theirs, so it stops -- that is L25, and there is nothing left to play it
      with once they leave the pool.

    * **The opponent broke the rules** (`player_b`). The match belongs to
      someone else, who has done nothing wrong. It keeps running and draws a
      replacement -- that is L26. A voided game counts toward neither the
      target nor anything else, so the ten effective games are still ahead of
      it.

    In both cases the violator's *own* queued or running match stops, if they
    have one: they have just been taken out of the pool (L22), so a match of
    theirs can never finish either.

    L24 holds throughout: no rating moves for either side, and the ratings of
    games already completed in the match are untouched.

    **Everything here is per track** (L48). The freeze, the rating lookup and
    the abort each name the match's track, so a violation on the human track
    leaves the AI-track entry and any AI-track match alone.
    """
    violator = outcomes.violator_of(verdict, player_a, player_b)
    problem_id, track = _track_of(cur, match_id)

    cur.execute(
        "UPDATE submissions SET frozen_at=?"
        " WHERE user_id=? AND problem_id=? AND track=? AND is_active=1",
        (now, violator, problem_id, track),
    )

    # The violator's own match always stops. When they are the owner this is
    # the same row as `match_id`; when they are the opponent it is a different
    # one, or none at all.
    cur.execute(
        "UPDATE matches SET status='aborted', finished_at=?, end_reason='violation'"
        " WHERE user_id=? AND problem_id=? AND track=?"
        "   AND status IN ('queued','running')",
        (now, violator, problem_id, track),
    )

    if violator == player_a:
        # The game's own match is the violator's, so the statement above has
        # already stopped it. Nothing more to do.
        return
    # The opponent violated: the owner's match survives. It starts a
    # replacement on the next tick.
