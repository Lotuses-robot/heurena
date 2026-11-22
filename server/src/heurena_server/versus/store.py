"""The versus tables' queries, in one place.

Three reads and one write. Each returns plain dicts the api layer can serialise
without making further decisions -- in particular "did I win" is answered here,
not left to the caller, because getting the a/b mapping wrong at a call site is
how an opponent's win shows up as a loss.

`ladder` and `my_games` are pure reads. `submit` is the only write, and it is a
single transaction: deactivate the old row, insert the new one, make sure the
rating exists. Dropping any of the three leaves a player in a state they cannot
get out of (no active code, or no rating and therefore no pool membership).
"""

from __future__ import annotations

from heurena_server.versus.rules import membership, outcomes

INITIAL_RATING = 1500


# ── submissions ──────────────────────────────────────────────────────────────


def submit(cur, *, user_id: int, problem_id: str, code: str, now: str) -> int:
    """Make `code` the active submission. Returns the new submission's id.

    Also ensures a rating row exists. A player with a submission but no rating
    is invisible to the pool query, which is a deadlock: they can never play,
    so the rating row would never be created.
    """
    cur.execute(
        "UPDATE submissions SET is_active=0"
        " WHERE user_id=? AND problem_id=? AND is_active=1",
        (user_id, problem_id),
    )
    cur.execute(
        "INSERT INTO submissions (user_id,problem_id,code,submitted_at,is_active)"
        " VALUES (?,?,?,?,1)",
        (user_id, problem_id, code, now),
    )
    submission_id = cur.lastrowid
    cur.execute(
        "INSERT INTO ratings (user_id,problem_id,value,updated_at)"
        " VALUES (?,?,?,?) ON CONFLICT (user_id,problem_id) DO NOTHING",
        (user_id, problem_id, INITIAL_RATING, now),
    )
    return submission_id


def active_submission(cur, *, user_id: int, problem_id: str) -> dict | None:
    """The current submission, with both freeze flags the api needs.

    `frozen` is about the active row; `ever_frozen` survives a resubmission and
    is what the interface shows as "this player has been penalised". The active
    flag alone would lose that history at the moment they come back.
    """
    cur.execute(
        "SELECT id, code, submitted_at, frozen_at FROM submissions"
        " WHERE user_id=? AND problem_id=? AND is_active=1",
        (user_id, problem_id),
    )
    row = cur.fetchone()
    if row is None:
        return None
    submission_id, code, submitted_at, frozen_at = row
    cur.execute(
        "SELECT COUNT(*) FROM submissions"
        " WHERE user_id=? AND problem_id=? AND frozen_at IS NOT NULL",
        (user_id, problem_id),
    )
    return {
        "id": submission_id,
        "code": code,
        "submitted_at": submitted_at,
        "frozen": frozen_at is not None,
        "ever_frozen": cur.fetchone()[0] > 0,
    }


# ── ladder ───────────────────────────────────────────────────────────────────


def ladder(cur, *, problem_id: str) -> list[dict]:
    """The ranking for one problem, frozen snapshot first.

    If a snapshot exists the problem has ended (L14) and the snapshot is
    authoritative -- the live ratings keep moving after that point, and showing
    them would mean the ladder changes after it was frozen.

    A snapshot with **zero rows** cannot be detected this way: the existence
    query and `is_ended` both ask `SELECT 1 ... LIMIT 1`, which cannot tell
    "frozen with nobody on it" from "not frozen yet". If everyone on the
    ladder was frozen when the end time passed (L46), the freeze writes
    nothing, the problem keeps reading `ongoing`, and the tick retries every
    second until somebody resubmits. Accepted: the visible ladder is empty
    either way, and the alternative is a second marker that needs a schema
    change this project has no migration for.
    """
    cur.execute(
        "SELECT 1 FROM rating_snapshots WHERE problem_id=? LIMIT 1", (problem_id,)
    )
    if cur.fetchone() is not None:
        return _frozen_ladder(cur, problem_id=problem_id)
    return live_ladder(cur, problem_id=problem_id)


def _frozen_ladder(cur, *, problem_id: str) -> list[dict]:
    cur.execute(
        "SELECT u.username, s.rating, s.rank FROM rating_snapshots s"
        " JOIN users u ON u.id=s.user_id"
        " WHERE s.problem_id=? ORDER BY s.rank",
        (problem_id,),
    )
    return [
        {"rank": rank, "username": name, "rating": rating}
        for name, rating, rank in cur.fetchall()
    ]


def live_ladder(cur, *, problem_id: str) -> list[dict]:
    """The ranking computed from `ratings` right now, frozen or not.

    Two membership rules, and both are load-bearing:

    * **A player must have finished an effective game.** A rating of 1500
      means either "never played" or "played badly and lost it all", and
      showing the first as a rank would fill the ladder with people who are
      not playing.
    * **A frozen player is not on it** (L46). The penalty is current state:
      resubmitting clears it, so the table flickers as players are penalised
      and recover. That is accepted -- the alternative was a final ladder that
      disagrees with the live one at the only moment it matters.

    The snapshot insert in `advance._freeze_ended_problems` uses the same two
    rules (via `membership.not_frozen_sql`); the test
    `test_the_frozen_ladder_matches_the_live_ladder` exists to keep them equal.
    """
    cur.execute(
        f"""
        SELECT u.username, r.user_id, r.value,
               (SELECT COUNT(*) FROM versus_records v
                  JOIN records rec ON rec.id = v.record_id
                 WHERE (v.player_a = r.user_id OR v.player_b = r.user_id)
                   AND v.match_id IN (SELECT id FROM matches
                                       WHERE problem_id = r.problem_id)
                   AND rec.state = 'finished'
                   AND {outcomes.effective_game_sql('v.verdict')})
          FROM ratings r JOIN users u ON u.id = r.user_id
         WHERE r.problem_id = ?
           AND {membership.not_frozen_sql()}
           AND EXISTS (
             SELECT 1 FROM versus_records v
               JOIN records rec ON rec.id = v.record_id
              WHERE (v.player_a = r.user_id OR v.player_b = r.user_id)
                AND v.match_id IN (SELECT id FROM matches
                                    WHERE problem_id = r.problem_id)
                AND rec.state = 'finished'
                AND {outcomes.effective_game_sql('v.verdict')})
         ORDER BY r.value DESC, r.user_id
        """,
        (problem_id,),
    )
    # rank ties are broken by user_id so the order is stable across requests.
    return [
        {"rank": index + 1, "username": name, "rating": value, "gamesPlayed": played}
        for index, (name, _uid, value, played) in enumerate(cur.fetchall())
    ]


# ── game history ─────────────────────────────────────────────────────────────


def my_games(
    cur, *, user_id: int, problem_id: str, page: int = 1, limit: int = 20
) -> dict:
    """Finished games this user was in, newest first, paginated.

    Each row is decoded from that user's side: `opponent`, `result` and `delta`
    are all "as seen by me". Doing it here means the api never has to work out
    whether the caller was a or b.
    """
    items = recent_games(cur, user_id=user_id, problem_id=problem_id,
                         limit=limit, offset=(page - 1) * limit)

    cur.execute(
        "SELECT COUNT(*) FROM versus_records v JOIN records rec ON rec.id=v.record_id"
        " WHERE (v.player_a=? OR v.player_b=?)"
        "   AND v.match_id IN (SELECT id FROM matches WHERE problem_id=?)"
        "   AND rec.state='finished'",
        (user_id, user_id, problem_id),
    )
    return {"items": items, "page": page, "limit": limit,
            "total": cur.fetchone()[0]}


def recent_games(cur, *, user_id: int, problem_id: str, limit: int,
                 offset: int = 0) -> list[dict]:
    """The newest `limit` finished games, decoded from this user's side.

    Shared by `/games` (paginated) and the problem page (a fixed short list),
    so the two can never disagree about what a game row looks like.

    **Only this user's games.** The problem page is public, and who played whom
    is the one thing the contract says nobody else may see.
    """
    cur.execute(
        """
        SELECT v.record_id, rec.finished_at, v.player_a, v.player_b,
               v.verdict,
               CASE WHEN v.player_a = ? THEN ub.username ELSE ua.username END,
               CASE WHEN v.player_a = ? THEN v.rating_a_before ELSE v.rating_b_before END,
               CASE WHEN v.player_a = ? THEN v.rating_a_after  ELSE v.rating_b_after  END
          FROM versus_records v
          JOIN records rec ON rec.id = v.record_id
          JOIN users ua ON ua.id = v.player_a
          JOIN users ub ON ub.id = v.player_b
         WHERE (v.player_a = ? OR v.player_b = ?)
           AND v.match_id IN (SELECT id FROM matches WHERE problem_id = ?)
           AND rec.state = 'finished'
         ORDER BY v.record_id DESC
         LIMIT ? OFFSET ?
        """,
        (user_id, user_id, user_id, user_id, user_id, problem_id, limit, offset),
    )
    return [_decode_game(row, user_id) for row in cur.fetchall()]


def _decode_game(row, user_id: int) -> dict:
    record_id, finished_at, a, _b, verdict, opponent, before, after = row
    me_is_a = a == user_id

    if verdict is None:
        result = "failed"
    elif verdict == "draw":
        result = "draw"
    elif verdict in ("a_violation", "b_violation"):
        i_am_blamed = (verdict == "a_violation") == me_is_a
        result = "void_self" if i_am_blamed else "void_opponent"
    elif verdict in ("a_win", "b_win"):
        i_won = (verdict == "a_win") == me_is_a
        result = "win" if i_won else "loss"
    else:  # pragma: no cover - the column CHECK rejects anything else
        raise ValueError(f"unexpected verdict {verdict!r}")

    delta = None if before is None or after is None else after - before
    return {
        "recordId": record_id,
        "finishedAt": finished_at,
        "opponent": opponent,
        "result": result,
        "ratingBefore": before,
        "ratingAfter": after,
        "delta": delta,
    }