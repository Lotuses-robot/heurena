"""The versus tables' queries, in one place.

Three reads and one write. Each returns plain dicts the api layer can serialise
without making further decisions -- in particular "did I win" is answered here,
not left to the caller, because getting the a/b mapping wrong at a call site is
how an opponent's win shows up as a loss.

`ladder` and `games_of` are pure reads. `submit` is the only write, and it is a
single transaction: deactivate the old row, insert the new one, make sure the
rating exists. Dropping any of the three leaves a player in a state they cannot
get out of (no active code, or no rating and therefore no pool membership).
"""

from __future__ import annotations

import json

from heurena_server.versus.rules import membership, outcomes

INITIAL_RATING = 1500


# ── submissions ──────────────────────────────────────────────────────────────


def submit(cur, *, user_id: int, problem_id: str, track: str, code: str,
           now: str) -> int:
    """Make `code` the active submission for this track. Returns its id.

    Also ensures a rating row exists for the track. A player with a submission
    but no rating is invisible to the pool query, which is a deadlock: they can
    never play, so the rating row would never be created.

    **Per track** (L48): the deactivation and the insert both carry `track`, so
    submitting AI code does not disturb the human-track entry, and a freeze on
    one is not cleared by submitting the other.
    """
    cur.execute(
        "UPDATE submissions SET is_active=0"
        " WHERE user_id=? AND problem_id=? AND track=? AND is_active=1",
        (user_id, problem_id, track),
    )
    cur.execute(
        "INSERT INTO submissions"
        " (user_id,problem_id,track,code,submitted_at,is_active)"
        " VALUES (?,?,?,?,?,1)",
        (user_id, problem_id, track, code, now),
    )
    submission_id = cur.lastrowid
    cur.execute(
        "INSERT INTO ratings (user_id,problem_id,track,value,updated_at)"
        " VALUES (?,?,?,?,?) ON CONFLICT (user_id,problem_id,track) DO NOTHING",
        (user_id, problem_id, track, INITIAL_RATING, now),
    )
    return submission_id


def active_submission(cur, *, user_id: int, problem_id: str,
                      track: str) -> dict | None:
    """The current submission for this track, with both freeze flags.

    `frozen` is about the active row; `ever_frozen` survives a resubmission and
    is what the interface shows as "this player has been penalised". The active
    flag alone would lose that history at the moment they come back.

    Both are scoped to the track (L48): being frozen on the human track does
    not mark the AI-track entry, and the AI track's resubmission does not clear
    a human-track freeze.
    """
    cur.execute(
        "SELECT id, code, submitted_at, frozen_at FROM submissions"
        " WHERE user_id=? AND problem_id=? AND track=? AND is_active=1",
        (user_id, problem_id, track),
    )
    row = cur.fetchone()
    if row is None:
        return None
    submission_id, code, submitted_at, frozen_at = row
    cur.execute(
        "SELECT COUNT(*) FROM submissions"
        " WHERE user_id=? AND problem_id=? AND track=? AND frozen_at IS NOT NULL",
        (user_id, problem_id, track),
    )
    return {
        "id": submission_id,
        "code": code,
        "submitted_at": submitted_at,
        "track": track,
        "frozen": frozen_at is not None,
        "ever_frozen": cur.fetchone()[0] > 0,
    }


# ── ladder ───────────────────────────────────────────────────────────────────


def ladder(cur, *, problem_id: str, track: str) -> list[dict]:
    """The ranking for one track, frozen snapshot first.

    If a snapshot exists the track has ended (L14) and the snapshot is
    authoritative -- the live ratings keep moving after that point, and showing
    them would mean the ladder changes after it was frozen.

    A snapshot with **zero rows** cannot be detected this way: the existence
    query and `is_ended` both ask `SELECT 1 ... LIMIT 1`, which cannot tell
    "frozen with nobody on it" from "not frozen yet". If everyone on the
    ladder was frozen when the end time passed (L46), the freeze writes
    nothing, the track keeps reading `ongoing`, and the tick retries every
    second until somebody resubmits. Accepted: the visible ladder is empty
    either way, and the alternative is a second marker that needs a schema
    change this project has no migration for.
    """
    cur.execute(
        "SELECT 1 FROM rating_snapshots WHERE problem_id=? AND track=? LIMIT 1",
        (problem_id, track),
    )
    if cur.fetchone() is not None:
        return _frozen_ladder(cur, problem_id=problem_id, track=track)
    return live_ladder(cur, problem_id=problem_id, track=track)


def _frozen_ladder(cur, *, problem_id: str, track: str) -> list[dict]:
    """The snapshot, row for row as it was frozen.

    Every column here was copied at the freeze rather than counted now, so this
    row says the same thing the live ladder said at the end -- including the
    record, which the final standings need as much as the rating does.
    """
    cur.execute(
        "SELECT u.username, s.rating, s.rank, s.wins, s.losses, s.draws,"
        "       s.forfeits, s.matches_played, s.last_game_at, s.last_submit_at"
        "  FROM rating_snapshots s"
        "  JOIN users u ON u.id=s.user_id"
        " WHERE s.problem_id=? AND s.track=? ORDER BY s.rank",
        (problem_id, track),
    )
    return [
        _ladder_row(rank, name, rating, wins, losses, draws, forfeits,
                    matches, last_game, last_submit)
        for (name, rating, rank, wins, losses, draws, forfeits, matches,
             last_game, last_submit) in cur.fetchall()
    ]


def live_ladder(cur, *, problem_id: str, track: str) -> list[dict]:
    """The ranking for one track, computed from `ratings` right now.

    Two membership rules, and both are load-bearing:

    * **A player must have finished an effective game on this track.** A
      rating of 1500 means either "never played" or "played badly and lost it
      all", and showing the first as a rank would fill the ladder with people
      who are not playing.
    * **A frozen player is not on it** (L46), per track (L48). The penalty is
      current state: resubmitting clears it, so the table flickers as players
      are penalised and recover. That is accepted -- the alternative was a
      final ladder that disagrees with the live one at the only moment it
      matters.

    The snapshot insert in `advance._freeze_ended_tracks` uses the same
    expressions (via `membership`); the test
    `test_the_frozen_ladder_matches_the_live_one_row_for_row` exists to keep
    them equal. Every count is scoped to this track, so a player's AI and
    human rows can carry different records.
    """
    cur.execute(
        f"""
        SELECT u.username, r.user_id, r.value,
               {membership.wins_sql()},
               {membership.losses_sql()},
               {membership.draws_sql()},
               {membership.forfeits_sql()},
               {membership.matches_played_sql()},
               {membership.last_game_sql()},
               {membership.last_submit_sql()}
          FROM ratings r JOIN users u ON u.id = r.user_id
         WHERE r.problem_id = ? AND r.track = ?
           AND {membership.not_frozen_sql()}
           AND {membership.has_effective_game_sql()}
         ORDER BY r.value DESC, r.user_id
        """,
        (problem_id, track),
    )
    # rank ties are broken by user_id so the order is stable across requests.
    # Row layout: name, user_id (the tiebreak, not returned), rating, then the
    # six membership counts in the order the SELECT lists them.
    return [
        _ladder_row(index + 1, name, value, wins, losses, draws, forfeits,
                    matches, last_game, last_submit)
        for index, (name, _uid, value, wins, losses, draws, forfeits, matches,
                    last_game, last_submit) in enumerate(cur.fetchall())
    ]


def _ladder_row(rank, name, rating, wins, losses, draws, forfeits,
                matches, last_game, last_submit) -> dict:
    """One ladder row, decoded once for both the live table and the snapshot.

    `gamesPlayed` is summed here rather than stored: it is the three counted
    results and nothing else, so a voided game is in none of them (L24) and the
    total is exactly "games that counted". `winRate` is `null` rather than 0
    when no game counted, so a player with only voided games is not shown as a
    loser.
    """
    played = wins + losses + draws
    return {
        "rank": rank,
        "username": name,
        "rating": rating,
        "gamesPlayed": played,
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "winRate": (wins / played) if played else None,
        "forfeits": forfeits,
        "matchesPlayed": matches,
        "lastGameAt": last_game,
        "lastSubmitAt": last_submit,
    }


# ── game history ─────────────────────────────────────────────────────────────


def games(
    cur, *, problem_id: str, track: str, page: int = 1, limit: int = 20,
    by: int | None = None,
) -> dict:
    """Finished games **on this track**, newest first, paginated (L52, L54).

    Not one person's history: `by` narrows it to the games one player was in,
    and without it the feed is the whole track. That is why the rows are
    **neutral** -- both players are named and `verdict` is the platform's own
    value, so a row means the same thing to every reader.

    `track` is required: a game feed belongs to one contest (L48). Reading two
    tracks means two requests, which is the honest cost of not having a
    "which track, or maybe all of them" mode in one query.
    """
    where, params = _games_where(problem_id, track=track, by=by)
    cur.execute(f"SELECT COUNT(*) FROM versus_records v"
                f" JOIN records rec ON rec.id=v.record_id"
                f" JOIN matches m ON m.id=v.match_id WHERE {where}", params)
    total = cur.fetchone()[0]

    cur.execute(
        f"""
        SELECT v.record_id, rec.finished_at, v.verdict, m.track,
               ua.username, ub.username,
               v.rating_a_before, v.rating_a_after,
               v.rating_b_before, v.rating_b_after
          FROM versus_records v
          JOIN records rec ON rec.id = v.record_id
          JOIN matches m ON m.id = v.match_id
          JOIN users ua ON ua.id = v.player_a
          JOIN users ub ON ub.id = v.player_b
         WHERE {where}
         ORDER BY v.record_id DESC
         LIMIT ? OFFSET ?
        """,
        params + [limit, (page - 1) * limit],
    )
    return {
        "items": [_neutral_game(row) for row in cur.fetchall()],
        "page": page, "limit": limit, "total": total,
    }


def _games_where(problem_id: str, *, track: str,
                 by: int | None) -> tuple[str, list]:
    """The WHERE both the count and the page use -- one definition."""
    where = "m.problem_id=? AND m.track=? AND rec.state='finished'"
    params: list = [problem_id, track]
    if by is not None:
        where += " AND (v.player_a=? OR v.player_b=?)"
        params += [by, by]
    return where, params


def _neutral_game(row) -> dict:
    """One row as the feed shows it: no owner, no relative result.

    `result` is the platform's verdict, not a win/loss from someone's side.
    A client reading "bob won" works it out from `playerA` plus `verdict`;
    guessing it here would only be right for one of the two readers.
    """
    (record_id, finished_at, verdict, track, a_name, b_name,
     a_before, a_after, b_before, b_after) = row
    return {
        "recordId": record_id,
        "track": track,
        "finishedAt": finished_at,
        "playerA": a_name,
        "playerB": b_name,
        "result": verdict,
        "ratingABefore": a_before,
        "ratingAAfter": a_after,
        "ratingBBefore": b_before,
        "ratingBAfter": b_after,
    }


# ── one game, for a viewer ───────────────────────────────────────────────────


def game_detail(cur, *, problem_id: str, record_id: int) -> dict | None:
    """One finished game with what a viewer needs to replay it.

    Returns None when the id does not name a finished game on this problem,
    so the caller can answer 404 without distinguishing "wrong problem" from
    "not finished" -- both mean "not something to show here".

    The board is included even though it can be rebuilt from `moves`: a
    renderer that only wants the final position should not have to replay the
    game, and the judge already computed it. `moves` is there for the replay.
    """
    cur.execute(
        """
        SELECT v.record_id, v.game_index, v.outcome, v.verdict,
               m.track, rec.finished_at,
               ua.username, ub.username,
               v.rating_a_before, v.rating_a_after,
               v.rating_b_before, v.rating_b_after
          FROM versus_records v
          JOIN records rec ON rec.id = v.record_id
          JOIN matches m ON m.id = v.match_id
          JOIN users ua ON ua.id = v.player_a
          JOIN users ub ON ub.id = v.player_b
         WHERE v.record_id = ? AND m.problem_id = ? AND rec.state = 'finished'
        """,
        (record_id, problem_id),
    )
    row = cur.fetchone()
    if row is None:
        return None
    (rid, game_index, raw_outcome, verdict, track, finished_at,
     a_name, b_name, a_before, a_after, b_before, b_after) = row

    detail = {
        "recordId": rid,
        "gameIndex": game_index,
        "track": track,
        "finishedAt": finished_at,
        "playerA": a_name,
        "playerB": b_name,
        "result": verdict,
        "ratingABefore": a_before,
        "ratingAAfter": a_after,
        "ratingBBefore": b_before,
        "ratingBAfter": b_after,
    }

    # A failed evaluation has no outcome; the row still exists, so a client
    # asking about it gets the identity fields and nothing to render.
    if raw_outcome is None:
        return detail

    try:
        parsed = json.loads(raw_outcome)
    except (TypeError, ValueError):
        # Cannot happen through the write path (the column CHECK is
        # json_valid), but a hand-edited row should not 500 the endpoint.
        return detail
    if not isinstance(parsed, dict):
        return detail

    # The judge bundles what a viewer needs under `data`; the platform copies
    # it verbatim and never looks inside (L57). Everything else the judge
    # wrote -- `seed`, `players`, `stderrTail` -- stays in the database.
    #
    # A judge that predates `data` has none; the response then carries the
    # identity block and nothing to render, which is the same shape a failed
    # evaluation gets.
    data = parsed.get("data")
    if isinstance(data, dict):
        detail["data"] = data
    return detail


# ── statistics ───────────────────────────────────────────────────────────────
#
# Everything here reads **platform fields only**: `verdict`, `reason`,
# `player_a/b` and `matches`. The judge's `outcome.data` is a pack's private
# shape -- gomoku puts a board in it, the next problem may put something else
# -- so no statistic may depend on it.
#
# `reason` is the one field a pack chooses that the platform counts (L60).
# The values differ per pack (`five_in_a_row`, `reversed:foul`, …) and the
# platform does not interpret them; it reports a histogram. `verdict` is the
# fixed five-value contract, so its keys are always all five.
#
# Both are indexed generated columns (schedule: `versus_records_verdict`,
# `versus_records_reason`), which is what keeps these queries flat as the
# table grows.


def _stats_where(problem_id: str, track: str | None,
                 player_id: int | None, *, records: bool = False
                 ) -> tuple[str, list]:
    """The shared filter, optionally narrowed.

    `records=True` adds `rec.state = 'finished'` and must match
    `_STATS_FROM_RECORDS`; without it the caller uses `_STATS_FROM`, where
    "finished" is implied by the histogram key being non-null.
    """
    clauses = ["m.problem_id = ?"]
    if records:
        clauses.append("rec.state = 'finished'")
    params: list = [problem_id]
    if track is not None:
        clauses.append("m.track = ?")
        params.append(track)
    if player_id is not None:
        clauses.append("(v.player_a = ? OR v.player_b = ?)")
        params += [player_id, player_id]
    return " AND ".join(clauses), params


#: The histograms join `versus_records` to `matches` and nothing else.
#:
#: Joining `records` as well cost 171 ms against 18 ms on 2180 games: the
#: query plan then walked `matches_by_track`, looked up every match's records
#: by match id, and touched `records` once per row -- so the index on `reason`
#: was never used.
#:
#: Dropping it is exact, not an approximation: both histogram keys are
#: `IS NOT NULL` filters on columns generated from `outcome`, and `outcome` is
#: only written when a result is settled. The one thing `records` still
#: answers is "finished with no result", which is why `noVerdict` keeps it.
_STATS_FROM = """
  FROM versus_records v
  JOIN matches m ON m.id = v.match_id
"""

#: `noVerdict` needs the record's state: the 8 games whose evaluation failed
#: have a finished record and no outcome.
_STATS_FROM_RECORDS = """
  FROM versus_records v
  JOIN records rec ON rec.id = v.record_id
  JOIN matches m ON m.id = v.match_id
"""


def stats(cur, *, problem_id: str, track: str | None,
          player_id: int | None) -> dict:
    """Counts over finished games.

    Two histograms and a few sums, each one indexed GROUP BY. Nothing here
    scales with the number of games beyond the index scan.

    `verdicts` always carries all five contract values, zero included: a
    client drawing a bar chart should not have to know which keys exist.

    `reasons` is a list, not a map: the values are a pack's vocabulary and
    the client should render whatever arrives. Sorted by count, ties by name,
    so two identical requests return the same order.

    `noVerdict` counts games whose evaluation failed before a judge answered.
    They are in `total` but in neither histogram -- a fact about the platform,
    not about a player.
    """
    where, params = _stats_where(problem_id, track, player_id)

    cur.execute(
        f"SELECT v.verdict, COUNT(*) {_STATS_FROM} WHERE {where}"
        f" AND v.verdict IS NOT NULL GROUP BY v.verdict",
        params,
    )
    counted = dict(cur.fetchall())
    verdicts = {value: counted.get(value, 0) for value in outcomes.RESULTS}

    cur.execute(
        f"SELECT v.reason, COUNT(*) {_STATS_FROM} WHERE {where}"
        f" AND v.reason IS NOT NULL GROUP BY v.reason",
        params,
    )
    reasons = [{"reason": r, "count": n}
               for r, n in sorted(cur.fetchall(), key=lambda x: (-x[1], x[0]))]

    nv_where, nv_params = _stats_where(problem_id, track, player_id,
                                       records=True)
    no_verdict = cur.execute(
        f"SELECT COUNT(*) {_STATS_FROM_RECORDS}"
        f" WHERE {nv_where} AND v.verdict IS NULL",
        nv_params,
    ).fetchone()[0]

    games = sum(verdicts.values())
    decided = verdicts["a_win"] + verdicts["b_win"]
    return {
        "total": games + no_verdict,
        "games": games,
        "noVerdict": no_verdict,
        "verdicts": verdicts,
        # Excludes draws and voids: neither says anything about either
        # player's strength, and counting them as half a win would invent a
        # number the platform never recorded.
        "decided": decided,
        "draws": verdicts["draw"],
        "voids": verdicts["a_violation"] + verdicts["b_violation"],
        "aWinRate": (verdicts["a_win"] / decided) if decided else None,
        "reasons": reasons,
        "tags": _tags(cur, problem_id=problem_id, track=track,
                      player_id=player_id),
    }


def _tags(cur, *, problem_id: str, track: str | None,
          player_id: int | None) -> list[dict]:
    """Tag counts, summed over the players in scope.

    Without `player_id` this is "how many times was `black win` credited on
    this problem" -- the sum over everybody, which is what the whole-problem
    view wants. With one, it is that player's own counts.

    Either way it is one indexed GROUP BY over `player_tags`, whose scope is
    (problem, track) -- not a scan of the games.
    """
    where = ["problem_id = ?"]
    params: list = [problem_id]
    if track is not None:
        where.append("track = ?")
        params.append(track)
    if player_id is not None:
        where.append("user_id = ?")
        params.append(player_id)
    cur.execute(
        f"SELECT tag, SUM(count) AS n FROM player_tags"
        f" WHERE {' AND '.join(where)}"
        f" GROUP BY tag ORDER BY n DESC, tag",
        params,
    )
    return [{"tag": tag, "count": n} for tag, n in cur.fetchall()]
