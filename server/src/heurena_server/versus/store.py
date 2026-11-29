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

import hashlib
import json

from heurena_server.versus.rules import membership, outcomes

INITIAL_RATING = 1500


# ── submissions ──────────────────────────────────────────────────────────────


def submit(cur, *, user_id: int, problem_id: str, track: str, code: str,
           language: str = "python", now: str,
           model: bytes | None = None) -> int:
    """Make `code` the active submission for this track. Returns its id.

    Also ensures a rating row exists for the track. A player with a submission
    but no rating is invisible to the pool query, which is a deadlock: they can
    never play, so the rating row would never be created.

    **Per track** (L48): the deactivation and the insert both carry `track`, so
    submitting AI code does not disturb the human-track entry, and a freeze on
    one is not cleared by submitting the other.

    `language` defaults to Python so every pre-v9 caller keeps working. It is
    validated by the api layer, not here -- this function's job is to store
    what it is given.

    `model` is the optional `model.bin` bytes. Three cases, from the design
    (`设计-model.bin的数据结构与流程.md` §2.3):

        None            reuse the previous submission's model, charge nothing
        bytes           a new model (or the same content again -- still
                        charged), `model_bytes = len(model)`

    **A zero-byte upload means "no model this time"**, which the caller
    normalises to None: an empty `model.bin` on disk would make
    `os.path.exists()` true and send the player's `np.load` down an error path
    that reads like corruption rather than absence.

    Quota is enforced by the caller, before this runs, because it needs
    `upload_quota_used` and a 409. This function only records what was paid.
    """
    model_id = None
    model_bytes = 0
    if model is not None:
        model_id = _model_id_for(cur, model, now)
        model_bytes = len(model)
    else:
        previous = active_submission(
            cur, user_id=user_id, problem_id=problem_id, track=track)
        if previous is not None:
            # **Zero cost, on purpose.** Carrying the same model forward must
            # not charge twice, or "I only changed the code" would silently
            # drain the quota.
            model_id = previous["model_id"]

    cur.execute(
        "UPDATE submissions SET is_active=0"
        " WHERE user_id=? AND problem_id=? AND track=? AND is_active=1",
        (user_id, problem_id, track),
    )
    cur.execute(
        "INSERT INTO submissions"
        " (user_id,problem_id,track,code,code_hash,size_bytes,language,"
        "  model_id,model_bytes,submitted_at,is_active)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,1)",
        (user_id, problem_id, track, code, code_hash(code),
         size_bytes(code), language, model_id, model_bytes, now),
    )
    submission_id = cur.lastrowid
    cur.execute(
        "INSERT INTO ratings (user_id,problem_id,track,value,updated_at)"
        " VALUES (?,?,?,?,?) ON CONFLICT (user_id,problem_id,track) DO NOTHING",
        (user_id, problem_id, track, INITIAL_RATING, now),
    )
    return submission_id


def _model_id_for(cur, content: bytes, now: str) -> int:
    """The id of a `models` row holding `content`, inserting one if needed.

    **Deduplication here is about bytes on disk, not quota.** Two submissions
    of the same model share one row (the hash is UNIQUE); each submission still
    records its own `model_bytes` and is still charged. That is the difference
    between "do not store the same 64 MiB twice" and "do not charge twice", and
    the user's rule is the second one only.
    """
    digest = hashlib.sha256(content).hexdigest()
    cur.execute("SELECT id FROM models WHERE hash=?", (digest,))
    row = cur.fetchone()
    if row is not None:
        # A collected model keeps its row with `content = NULL`. Uploading the
        # same bytes again revives it: the row is the model's identity, and its
        # content coming back is not a new model.
        cur.execute(
            "UPDATE models SET content=? WHERE id=? AND content IS NULL",
            (content, row[0]))
        return row[0]
    cur.execute(
        "INSERT INTO models (hash, content, size_bytes, created_at)"
        " VALUES (?,?,?,?)",
        (digest, content, len(content), now),
    )
    return cur.lastrowid


#: Upload quota: how much one player may upload across all submissions on one
#: problem, and how large one upload may be. Both are the user's numbers, not
#: derived (`规格-model.bin提交.md` §零).
UPLOAD_QUOTA_BYTES = 512 * 1024 * 1024
MODEL_MAX_BYTES = 64 * 1024 * 1024


def model_hash_of(cur, model_id: int | None) -> str | None:
    """The sha256 of a `models` row, or None when there is no model.

    **Kept after collection.** Collection sets `content = NULL` and leaves the
    row, so this answers "which file was it" for a model that is no longer on
    disk (`011_models.sql`). The interface can therefore say "carried a 16.8 MB
    model, hash abc…" forever, which is the whole reason the row is not
    deleted.

    A `model_id` that names no row means the database and the schema disagree;
    that is not this function's problem to report, and None is the honest
    answer for "no model to name".
    """
    if model_id is None:
        return None
    row = cur.execute(
        "SELECT hash FROM models WHERE id=?", (model_id,)).fetchone()
    return row[0] if row is not None else None


def upload_quota_used(cur, *, user_id: int, problem_id: str,
                      track: str) -> int:
    """How much upload quota this player has spent on **this track**.

    Summed over **submissions**, not over `models`: quota is charged per
    upload and never refunded, and summing the models table would
    deduplicate the same content uploaded twice (`设计-model.bin数据结构与流程.md`
    §1.2).

    **Narrowed by track.** The user's rule is "512 MiB per person per track":
    the AI track and the human track are separate contests, a player may want
    a different model in each, and charging one against the other would make
    entering both tracks cost twice for the same work.

    That means the total a person can occupy on one problem is
    `tracks x 512 MiB`, which is the intended reading -- not an oversight.

    **Bytes on disk are still shared.** `_model_id_for` dedups by hash across
    tracks, so uploading one model to both tracks stores it once while
    charging each track once. That is deliberate: the quota is a policy about
    uploads, the blob store is a policy about disk, and they are allowed to
    answer different questions (`_model_id_for`'s docstring).

    No separate quota table. The heaviest real pair is 31 rows (measured
    2026-11-25 against a production backup), so this is an index scan over a
    few dozen rows; a denormalised counter would add a second source of truth
    for a query that costs microseconds.
    """
    cur.execute(
        "SELECT COALESCE(SUM(model_bytes), 0) FROM submissions"
        " WHERE user_id=? AND problem_id=? AND track=?",
        (user_id, problem_id, track),
    )
    return cur.fetchone()[0]


def model_of(cur, submission_id: int) -> dict | None:
    """The model a submission carries, or None.

    `content` is None for a collected model: the row and hash survive. Callers
    that need the bytes must check.
    """
    cur.execute(
        "SELECT m.id, m.hash, m.content, m.size_bytes"
        "  FROM submissions s JOIN models m ON m.id = s.model_id"
        " WHERE s.id=?",
        (submission_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return {"id": row[0], "hash": row[1], "content": row[2],
            "size_bytes": row[3]}


def collect_models(cur) -> list[tuple[str, int]]:
    """Free every model nothing can still need. Returns `(hash, size)` pairs.

    The criterion is **not** "not the newest". A player may resubmit while
    their opponent's game is in flight -- `_require_not_in_match` only stops the
    submitter -- and record #157 is the measured case: player b's submission
    was replaced 25 seconds before dispatch, and collecting on "newest" would
    have left that game with no `model.bin`, a read error, and a violation
    charged to a player who did nothing wrong.

    So the model survives while **any** of these is true:

    * an active submission (`is_active = 1`) references it;
    * a submission referenced by a `created` or `dispatched` record uses it --
      that record has not run yet.

    Everything else has its `content` set to NULL. The row, hash, id and size
    stay, so `submissions.model_id` remains valid and the interface can still
    show what the model was.

    **Returns what was collected so the caller can delete the files.** The
    bytes exist twice -- a BLOB in `models` and a file under `models_dir` -- and
    leaving the file behind after the row is cleared would make `modelRef` point
    at a blob the platform says it no longer has, which is worse than no path
    at all (the driver would happily read a model the quota says is gone).

    Called after each submission, inside the same transaction. Cheap: one
    `UPDATE` over the rows that still have content, which is at most the number
    of models ever uploaded.
    """
    cur.execute(
        "SELECT id, hash, size_bytes FROM models WHERE content IS NOT NULL"
    )
    present = cur.fetchall()

    cur.execute(
        """
        UPDATE models SET content = NULL
         WHERE content IS NOT NULL
           AND id NOT IN (
               SELECT s.model_id FROM submissions s
                WHERE s.model_id IS NOT NULL
                  AND (s.is_active = 1
                       OR s.id IN (
                           SELECT v.submission_a FROM versus_records v
                             JOIN records r ON r.id = v.record_id
                            WHERE r.state IN ('created','dispatched')
                           UNION
                           SELECT v.submission_b FROM versus_records v
                             JOIN records r ON r.id = v.record_id
                            WHERE r.state IN ('created','dispatched')))
           )
        """
    )
    if cur.rowcount == 0:
        return []

    kept = {row[0] for row in cur.execute(
        "SELECT id FROM models WHERE content IS NOT NULL")}
    return [(digest, size) for (model_id, digest, size) in present
            if model_id not in kept]


def write_model_file(models_dir: str, *, digest: str, content: bytes) -> str:
    """Put the bytes where `modelRef` points. Returns the path.

    **The server writes the file; the payload only carries the path.** That is
    contract §1.3 ①: a 64 MiB model never travels in JSON, and the driver reads
    the same-machine file directly.

    Content-addressed (`<sha256>.bin`), so two players uploading the same model
    write the same file and there is no ordering question between them: an
    existing file with the right name already has the right bytes, and the
    hash is what named it.

    Written via a temporary file in the same directory and renamed, so the
    driver can never see a half-written blob: `os.replace` is atomic within a
    filesystem, and a partially uploaded model read by a running game would be
    a corrupt model, not a missing one.
    """
    import os
    import tempfile

    try:
        os.makedirs(models_dir, exist_ok=True)
    except PermissionError as e:
        # The default path is `/srv/heurena/models`, which a non-root server
        # cannot create. Without this the caller gets a bare 500 whose only
        # clue is a traceback in the log; the operator needs to know the two
        # ways out (chown it, or pass `--models-dir`).
        raise RuntimeError(
            f"cannot create the model directory {models_dir!r}: {e}. Either "
            f"make it writable by this user, or start the server with "
            f"--models-dir pointing at one that already is."
        ) from e
    path = os.path.join(models_dir, f"{digest}.bin")
    if os.path.exists(path):
        return path
    handle, temporary = tempfile.mkstemp(dir=models_dir, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(content)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return path


def active_submission(cur, *, user_id: int, problem_id: str,
                      track: str) -> dict | None:
    """The current submission for this track, with both freeze flags.

    `frozen` is about the active row; `ever_frozen` survives a resubmission and
    is what the interface shows as "this player has been penalised". The active
    flag alone would lose that history at the moment they come back.

    Both are scoped to the track (L48): being frozen on the human track does
    not mark the AI-track entry, and the AI track's resubmission does not clear
    a human-track freeze.

    **`model_bytes` is what this submission paid, not how big the model is.**
        A resubmission carrying no file reuses the previous model and records
        `model_bytes = 0`, which is correct for the quota (nothing was charged)
        and wrong for anything that wants the size. `model_size` is the model
        itself, read from `models` through the same `model_id`, and is what a
        client showing "current model: 0.5 MiB" needs.

        They were one field until the interface displayed 0.0 MiB for a 0.47 MiB
        model: the two questions had been conflated because the answers happened
        to agree for the first upload and never again.
        """
    cur.execute(
        "SELECT s.id, s.code, s.code_hash, s.size_bytes, s.submitted_at,"
        "       s.frozen_at, s.language, s.model_id, s.model_bytes,"
        "       m.size_bytes"
        "  FROM submissions s LEFT JOIN models m ON m.id = s.model_id"
        " WHERE s.user_id=? AND s.problem_id=? AND s.track=? AND s.is_active=1",
        (user_id, problem_id, track),
    )
    row = cur.fetchone()
    if row is None:
        return None
    (submission_id, code, digest, size, submitted_at, frozen_at,
     language, model_id, model_bytes, model_size) = row
    cur.execute(
        "SELECT COUNT(*) FROM submissions"
        " WHERE user_id=? AND problem_id=? AND track=? AND frozen_at IS NOT NULL",
        (user_id, problem_id, track),
    )
    return {
        "id": submission_id,
        "code": code,
        "code_hash": digest,
        "size_bytes": size,
        "submitted_at": submitted_at,
        "language": language,
        "track": track,
        "frozen": frozen_at is not None,
        "ever_frozen": cur.fetchone()[0] > 0,
        # The model this submission carries (v11). `model_id` is None when it
        # has none; `model_bytes` is what it paid, which the quota total needs
        # and which is deliberately not recomputed from `models`.
        "model_id": model_id,
        "model_bytes": model_bytes,
        # How big that model actually is. `None` when there is no model; the
        # row keeps its size after collection, so this stays answerable.
        "model_size": model_size,
    }


# ── ladder ───────────────────────────────────────────────────────────────────


def ladder(cur, *, problem_id: str, track: str, frozen: bool) -> list[dict]:
    """The ranking for one track, frozen snapshot first.

    `frozen` is passed in rather than asked here. "Has this track ended" is a
    phase question, and phases belong to the problem type (`versus/api.py`'s
    `track_phases`); this module is the data layer and must not know what
    "ended" means. It was asked here until 2026-11-29 and that is what made
    the same predicate exist in three places.

    What this module still decides is which *table* the rows come from, which
    is exactly the difference between a frozen and a live ladder.

    A snapshot with **zero rows** cannot be detected from the table itself:
    an existence query cannot tell "frozen with nobody on it" from "not
    frozen yet". The caller's `frozen` argument fixes that for every problem
    type that stores its own phase; versus still derives it from the snapshot
    and keeps L46's accepted limitation (everyone frozen at the end time
    leaves the ladder reading live). Engineering has no such hole.
    """
    if frozen:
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
        "       s.forfeits, s.matches_played, s.last_game_at, s.last_submit_at,"
        "       s.submission_id, s.code_hash, s.language, s.cur_wins,"
        "       s.cur_losses, s.cur_draws"
        "  FROM rating_snapshots s"
        "  JOIN users u ON u.id=s.user_id"
        " WHERE s.problem_id=? AND s.track=? ORDER BY s.rank",
        (problem_id, track),
    )
    return [
        _ladder_row(rank, name, rating, wins, losses, draws, forfeits,
                    matches, last_game, last_submit,
                    # `None` rather than an empty block when the freeze had no
                    # submission recorded (a snapshot written before L64).
                    None if submission is None else {
                        "submissionId": submission,
                        "codeHash": code_hash_value,
                        "language": language,
                        "submittedAt": last_submit,
                        "wins": cur_wins,
                        "losses": cur_losses,
                        "draws": cur_draws,
                    })
        for (name, rating, rank, wins, losses, draws, forfeits, matches,
             last_game, last_submit, submission, code_hash_value, language,
             cur_wins, cur_losses, cur_draws) in cur.fetchall()
    ]


def live_ladder(cur, *, problem_id: str, track: str) -> list[dict]:
    """The ranking for one track, computed from `ratings` right now.

    Two membership rules, and both are load-bearing:

    * **A player must have an active, unfrozen submission on this track**
      (L64). Submitting is what joins a contest; a player who has done so is
      on the ladder at 1500 with a 0-0 record until they play. The old rule
      required a finished game, which hid exactly the people a fresh track
      needs to show.
    * **A frozen player is not on it** (L46), per track (L48). The penalty is
      current state: resubmitting clears it, so the table flickers as players
      are penalised and recover. That is accepted -- the alternative was a
      final ladder that disagrees with the live one at the only moment it
      matters.

    The snapshot insert in `advance._freeze_ended_tracks` joins the same
    aggregate (`membership.record_totals_sql`), so the two cannot disagree --
    which is the property
    `test_the_frozen_ladder_matches_the_live_one_row_for_row` protects. Every
    count is scoped to this track, so a player's AI and human rows can carry
    different records.

    **One pass, not one per column.** The record columns used to be six
    correlated scalar subqueries, each re-running the same three-table join
    for every player -- 145ms on the production database. The aggregate below
    scans that join once and groups by player (L68).
    """
    cur.execute(
        f"""
        SELECT u.username, r.user_id, r.value,
               COALESCE(tot.wins, 0),
               COALESCE(tot.losses, 0),
               COALESCE(tot.draws, 0),
               COALESCE(tot.forfeits, 0),
               {membership.matches_played_sql()},
               tot.last_game,
               {membership.last_submit_sql()}
          FROM ratings r JOIN users u ON u.id = r.user_id
          LEFT JOIN ({membership.record_totals_sql()}) tot
                 ON tot.user_id = r.user_id
         WHERE r.problem_id = :problem_id AND r.track = :track
           AND {membership.not_frozen_sql()}
           AND {membership.in_pool_sql()}
         ORDER BY r.value DESC, r.user_id
        """,
        {"problem_id": problem_id, "track": track,
         "tot_problem": problem_id, "tot_track": track},
    )
    # rank ties are broken by user_id so the order is stable across requests.
    rows = cur.fetchall()
    current = _current_by_user(cur, problem_id=problem_id, track=track,
                               user_ids=[row[1] for row in rows])
    return [
        _ladder_row(index + 1, name, value, wins, losses, draws, forfeits,
                    matches, last_game, last_submit, current.get(uid))
        for index, (name, uid, value, wins, losses, draws, forfeits, matches,
                    last_game, last_submit) in enumerate(rows)
    ]


def _current_by_user(cur, *, problem_id: str, track: str,
                     user_ids: list[int]) -> dict[int, dict]:
    """Each player's active submission and that program's own record.

    One query for the whole page, not one per row: the ladder can have a
    dozen players and a per-row query would be a dozen round trips.

    The counts come from `submission_stats`, keyed by submission (L64). A
    program that has not played yet has no rows -- it reports zeros, which is
    the honest answer for a fresh submission.
    """
    if not user_ids:
        return {}
    marks = ",".join("?" * len(user_ids))
    cur.execute(
        f"""
        SELECT s.user_id, s.id, s.submitted_at, s.code_hash, s.language,
               COALESCE(SUM(CASE WHEN st.tag='win'  THEN st.count END), 0),
               COALESCE(SUM(CASE WHEN st.tag='loss' THEN st.count END), 0),
               COALESCE(SUM(CASE WHEN st.tag='draw' THEN st.count END), 0)
          FROM submissions s
          LEFT JOIN submission_stats st ON st.submission_id = s.id
         WHERE s.problem_id = ? AND s.track = ? AND s.is_active = 1
           AND s.user_id IN ({marks})
         GROUP BY s.user_id, s.id, s.submitted_at
        """,
        [problem_id, track, *user_ids],
    )
    return {
        user_id: {
            "submissionId": submission_id,
            "codeHash": code_hash_value,
            "language": language,
            "submittedAt": submitted_at,
            "wins": wins,
            "losses": losses,
            "draws": draws,
        }
        for user_id, submission_id, submitted_at, code_hash_value, language,
            wins, losses, draws
        in cur.fetchall()
    }


def _ladder_row(rank, name, rating, wins, losses, draws, forfeits,
                matches, last_game, last_submit, current=None) -> dict:
    """One ladder row, decoded once for both the live table and the snapshot.

    `gamesPlayed` is summed here rather than stored: it is the three counted
    results and nothing else, so a voided game is in none of them (L24) and the
    total is exactly "games that counted".

    **No derived rates.** A win rate is `wins / gamesPlayed`; sending it would
    mean choosing a denominator (draws? voids? no-contests?) on the client's
    behalf. The counts are here; the ratio is the client's to define.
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
        "forfeits": forfeits,
        "matchesPlayed": matches,
        "lastGameAt": last_game,
        "lastSubmitAt": last_submit,
        # The current program's own record, or None when there is no active
        # submission (which, on the ladder, cannot happen -- membership
        # requires one -- but a snapshot can hold a row frozen before this).
        "current": current,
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
               v.rating_b_before, v.rating_b_after,
               v.submission_a, v.submission_b,
               sa.code_hash, sa.language, sb.code_hash, sb.language
          FROM versus_records v
          JOIN records rec ON rec.id = v.record_id
          JOIN matches m ON m.id = v.match_id
          JOIN users ua ON ua.id = v.player_a
          JOIN users ub ON ub.id = v.player_b
          LEFT JOIN submissions sa ON sa.id = v.submission_a
          LEFT JOIN submissions sb ON sb.id = v.submission_b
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
     a_before, a_after, b_before, b_after,
     submission_a, submission_b, hash_a, lang_a, hash_b, lang_b) = row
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
        # Which program each side ran (L64). `null` for games settled before
        # the column existed; the hash is null with it.
        "submissionA": submission_a,
        "submissionB": submission_b,
        "codeHashA": hash_a,
        "codeHashB": hash_b,
        # What each program was written in (v10). The feed is the only place a
        # spectator learns a match was C++ against Python.
        "languageA": lang_a,
        "languageB": lang_b,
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
               v.rating_b_before, v.rating_b_after,
               v.submission_a, v.submission_b,
               sa.code_hash, sa.language, sb.code_hash, sb.language
          FROM versus_records v
          JOIN records rec ON rec.id = v.record_id
          JOIN matches m ON m.id = v.match_id
          JOIN users ua ON ua.id = v.player_a
          JOIN users ub ON ub.id = v.player_b
          LEFT JOIN submissions sa ON sa.id = v.submission_a
          LEFT JOIN submissions sb ON sb.id = v.submission_b
         WHERE v.record_id = ? AND m.problem_id = ? AND rec.state = 'finished'
        """,
        (record_id, problem_id),
    )
    row = cur.fetchone()
    if row is None:
        return None
    (rid, game_index, raw_outcome, verdict, track, finished_at,
     a_name, b_name, a_before, a_after, b_before, b_after,
     submission_a, submission_b, hash_a, lang_a, hash_b, lang_b) = row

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
        "submissionA": submission_a,
        "submissionB": submission_b,
        "codeHashA": hash_a,
        "codeHashB": hash_b,
        "languageA": lang_a,
        "languageB": lang_b,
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


def code_hash(code: str) -> str:
    """The full sha256 of a submission's source, as hex.

    **The whole hash, not a prefix.** A client that wants seven characters to
    display can slice it; a client that wants to compare programs gets the
    full value and no ambiguity. The platform has no opinion about how much
    of it is shown.

    Stored in `submissions.code_hash` as well as computed here (v8). The two
    cannot disagree: `code` is never updated, so this is a pure function of a
    column that cannot change. The column exists because the games feed used
    to join two submissions per row and read their source -- 131 KB and 37 ms
    for a page of ten -- only to hash it.
    """
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def size_bytes(code: str) -> int:
    """The source's length in UTF-8 bytes -- the number `code_max_bytes` limits.

    Its own function because it is **not** what SQL's `LENGTH(code)` returns:
    that counts characters, so a submission with non-ASCII characters would
    report a size smaller than the limit that admitted it. Stored in
    `submissions.size_bytes` (v8) for the same reason the hash is.
    """
    return len(code.encode("utf-8"))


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


#: The four outcomes every stats response carries, always all four.
#:
#: **`outcomes` always has the same keys**, whether or not `by` was given --
#: a client renders one shape. What changes is the point of view:
#:
#:   no `by`    side a's record. "win" is a game side a won, "loss" one it
#:              lost. Side a is the match owner (L32), so this is a real
#:              question -- it is not "the platform won".
#:   with `by`  that player's record, whichever side they were on.
#:
#: `no-contest` is what the opponent of a violator gets: the game happened,
#: it counted for nothing, and calling it a loss would blame someone the
#: platform did not blame.
OUTCOMES = ("win", "loss", "draw", "no-contest")


def _outcome_sql(player_id: int | None) -> tuple[str, list]:
    """`SELECT <outcome>, COUNT(*) ... GROUP BY 1`, from one point of view.

    Without a player, "win" and "loss" have no owner -- so the question
    becomes the one a spectator asks: how many games ended in a win for the
    side that won, how many were drawn, how many were voided. Wrapped in a
    CASE that maps the verdict onto the four outcome names, so a client
    renders one set of keys whether or not it passed `by`.
    """
    if player_id is None:
        # Point of view: side a. A game is "won" if a won and "lost" if a
        # lost, which is the same question the ladder asks about a player --
        # just with the side fixed instead of supplied.
        return (
            "CASE v.verdict"
            "  WHEN 'a_win' THEN 'win' WHEN 'b_win' THEN 'loss'"
            "  WHEN 'draw' THEN 'draw' ELSE 'no-contest' END",
            [],
        )
    # The player's own view: a win on their side is a win, the same verdict
    # on the other side is a loss.
    return (
        "CASE"
        "  WHEN v.verdict IN ('a_violation','b_violation') THEN 'no-contest'"
        "  WHEN v.verdict = 'draw' THEN 'draw'"
        "  WHEN v.verdict = 'a_win' THEN"
        "    CASE WHEN v.player_a = ? THEN 'win' ELSE 'loss' END"
        "  WHEN v.verdict = 'b_win' THEN"
        "    CASE WHEN v.player_b = ? THEN 'win' ELSE 'loss' END"
        "  ELSE 'no-contest' END",
        [player_id, player_id],
    )


def stats(cur, *, problem_id: str, track: str | None,
          player_id: int | None, tag_vocabulary: tuple[str, ...] = ()) -> dict:
    """Counts over finished games, from one point of view.

    Three things, each one indexed GROUP BY:

        outcomes  how games ended -- one set of keys either way
        reasons   why, in the pack's own words
        tags      per-player label counts

    **`outcomes` changes meaning with `by`, and that is the point.** Without
    it, "win" means *a game that had a winning side*; with it, "win" means
    *this player won*. Asking a personal question and getting a/b-side
    numbers was the confusion that made the old shape hard to read.

    `total` is every finished game, `noVerdict` the ones whose evaluation
    failed before a judge answered. Those are in the total and in none of the
    outcomes -- a fact about the platform, not about a player.
    """
    where, params = _stats_where(problem_id, track, player_id)

    outcome_expr, outcome_params = _outcome_sql(player_id)
    # **GROUP BY the expression, not the alias.** `versus_records` has a
    # column called `outcome` (the judge's JSON), so `GROUP BY outcome` binds
    # to that column and groups by raw JSON -- one group per game. The alias
    # is for the result set only.
    # The expression appears twice (SELECT and GROUP BY) and each copy may
    # carry its own `?`, so the parameter list repeats it in the same order.
    cur.execute(
        f"SELECT {outcome_expr} AS outcome_name, COUNT(*) {_STATS_FROM}"
        f" WHERE {where} AND v.verdict IS NOT NULL"
        f" GROUP BY {outcome_expr}",
        outcome_params + params + outcome_params,
    )
    counted = dict(cur.fetchall())
    outcomes_map = {name: counted.get(name, 0) for name in OUTCOMES}

    cur.execute(
        f"SELECT v.reason, COUNT(*) {_STATS_FROM} WHERE {where}"
        f" AND v.reason IS NOT NULL GROUP BY v.reason",
        params,
    )
    # A map, like `outcomes` and `tags`: one shape for every histogram a
    # client renders. Sorted by count on the way out would be lost in a JSON
    # object anyway, so ordering is the client's business.
    reasons = dict(cur.fetchall())

    nv_where, nv_params = _stats_where(problem_id, track, player_id,
                                       records=True)
    no_verdict = cur.execute(
        f"SELECT COUNT(*) {_STATS_FROM_RECORDS}"
        f" WHERE {nv_where} AND v.verdict IS NULL",
        nv_params,
    ).fetchone()[0]

    counted_games = sum(outcomes_map.values())
    result = {
        "total": counted_games + no_verdict,
        "noVerdict": no_verdict,
        "outcomes": outcomes_map,
        "reasons": reasons,
        "tags": _tags(cur, problem_id=problem_id, track=track,
                      player_id=player_id, vocabulary=tag_vocabulary),
    }
    return result


def _tags(cur, *, problem_id: str, track: str | None,
          player_id: int | None,
          vocabulary: tuple[str, ...] = ()) -> dict:
    """Tag counts, summed over the players in scope.

    Without `player_id` this is "how many times was `black win` credited on
    this problem" -- the sum over everybody, which is what the whole-problem
    view wants. With one, it is that player's own counts.

    Either way it is one GROUP BY over `submission_stats`, scoped by joining
    back through `submissions` -- not a scan of the games (L64).

    The join is cheap in practice: `submissions` holds one row per program
    ever written (98 today), and `submission_stats` is keyed on it.
    """
    where = ["s.problem_id = ?"]
    params: list = [problem_id]
    if track is not None:
        where.append("s.track = ?")
        params.append(track)
    if player_id is not None:
        where.append("s.user_id = ?")
        params.append(player_id)
    cur.execute(
        f"SELECT st.tag, SUM(st.count)"
        f"  FROM submission_stats st"
        f"  JOIN submissions s ON s.id = st.submission_id"
        f" WHERE {' AND '.join(where)}"
        f" GROUP BY st.tag",
        params,
    )
    counted = dict(cur.fetchall())
    # The pack declares the tags its judge can emit; every one of them is
    # present, zero included, so a client can render a fixed set of rows
    # without first asking which tags exist (the same rule `outcomes` uses).
    # Tags the counts know but the declaration does not are still reported --
    # a judge that emits an undeclared tag should be visible, not hidden.
    return {tag: counted.get(tag, 0) for tag in vocabulary} | counted


# ── one player's history on a track ──────────────────────────────────────────


def history(cur, *, user_id: int, problem_id: str, track: str) -> dict:
    """One player's submissions and games on a track, as one sorted timeline.

    Two indexed reads, then a merge in Python: SQLite has no clean way to
    UNION two differently-shaped rows and keep them stably ordered, and the
    row counts here are in the hundreds.

    The rows are deliberately narrow. A timeline is drawn, not read as a
    table, so `playerA` / `playerB` / `track` -- constant for the whole
    response -- are not repeated on every event.
    """
    cur.execute(
        """
        SELECT id, submitted_at, code_hash, size_bytes, language
          FROM submissions
         WHERE user_id = ? AND problem_id = ? AND track = ?
        """,
        (user_id, problem_id, track),
    )
    submissions = []
    #: submission id -> what the game events below need to name the program.
    #:
    #: Both fields, because a timeline that names a program by digest alone
    #: leaves the reader guessing whether a dip in the curve came from
    #: rewriting the search or from switching language.
    programs: dict[int, dict] = {}
    for sid, submitted_at, digest, size, language in cur.fetchall():
        programs[sid] = {"codeHash": digest, "language": language}
        submissions.append({
            "type": "submit", "at": submitted_at, "submissionId": sid,
            "codeHash": digest, "sizeBytes": size, "language": language,
        })

    # `result` is this player's, so the verdict is translated against which
    # side they were on. `no_contest` covers the opponent of a violator:
    # the game happened, it counted for nothing.
    cur.execute(
        """
        SELECT v.record_id, rec.finished_at,
               CASE WHEN v.player_a = :me THEN 'a' ELSE 'b' END AS side,
               v.verdict,
               CASE WHEN v.player_a = :me THEN v.rating_a_before
                    ELSE v.rating_b_before END,
               CASE WHEN v.player_a = :me THEN v.rating_a_after
                    ELSE v.rating_b_after END,
               CASE WHEN v.player_a = :me THEN v.submission_a
                    ELSE v.submission_b END
          FROM versus_records v
          JOIN records rec ON rec.id = v.record_id
          JOIN matches m ON m.id = v.match_id
         WHERE m.problem_id = :problem AND m.track = :track
           AND (v.player_a = :me OR v.player_b = :me)
           AND rec.state = 'finished'
           AND v.verdict IS NOT NULL
        """,
        {"me": user_id, "problem": problem_id, "track": track},
    )
    games = []
    for (record_id, finished_at, side, verdict, before, after,
         submission) in cur.fetchall():
        event = {
            "type": "game",
            "at": finished_at,
            "recordId": record_id,
            "result": _own_result(verdict, side),
            "ratingBefore": before,
            "ratingAfter": after,
            "submissionId": submission,
        }
        # Every game was played by a submission this player made, so the
        # program's identity is already in `programs`; looking it up costs
        # nothing and avoids repeating it per event.
        known = programs.get(submission)
        if known is not None:
            event.update(known)
        games.append(event)

    # Ties keep submissions first: a submission that lands in the same second
    # as a game should read as "the code was there before the game".
    items = submissions + games
    items.sort(key=lambda e: (e["at"], 0 if e["type"] == "submit" else 1))
    return {"items": items, "total": len(items)}


#: A verdict, from one side's point of view.
_OWN_RESULT = {
    ("a_win", "a"): "win", ("a_win", "b"): "loss",
    ("b_win", "a"): "loss", ("b_win", "b"): "win",
    ("draw", "a"): "draw", ("draw", "b"): "draw",
    ("a_violation", "a"): "violation", ("a_violation", "b"): "no_contest",
    ("b_violation", "a"): "no_contest", ("b_violation", "b"): "violation",
}


def _own_result(verdict: str, side: str) -> str:
    """`win` / `loss` / `draw` / `violation` / `no_contest` for one side."""
    return _OWN_RESULT.get((verdict, side), "unknown")


def submission_stats(cur, *, submission_id: int) -> dict | None:
    """Everything known about one program's record.

    **The complete picture, not a curve.** `history` gives a player's events
    so a chart can be drawn; this answers "how did this program do" in one
    object -- the counts, the reasons, the tags, and when it was in play.

    **No source code here.** Whether the author may see it is decided in
    `versus.api.submission_stats`, which knows who is asking; this function
    answers "what did this program do" for anyone (L64).

    None when the id names no submission: the caller turns that into a 404.
    """
    cur.execute(
        "SELECT s.id, s.user_id, s.problem_id, s.track, s.submitted_at,"
        "       s.is_active, s.frozen_at, s.code_hash, s.size_bytes, s.language,"
        "       s.model_id"
        "  FROM submissions s WHERE s.id=?",
        (submission_id,),
    )
    row = cur.fetchone()
    if row is None:
        return None
    (sid, user_id, problem_id, track, submitted_at, is_active, frozen_at,
     digest, size, language, model_id) = row

    cur.execute(
        "SELECT tag, count FROM submission_stats WHERE submission_id=?",
        (sid,),
    )
    tags = dict(cur.fetchall())

    # The five ways a game can end, from this program's side. `violation` is
    # in the list because it is one: the program was in a game and the game
    # was voided against it.
    outcomes = {name: tags.pop(name, 0) for name in
                ("win", "loss", "draw", "violation", "no_contest")}
    games = sum(outcomes.values())

    cur.execute(
        "SELECT MIN(rec.finished_at), MAX(rec.finished_at), COUNT(*)"
        "  FROM versus_records v JOIN records rec ON rec.id = v.record_id"
        " WHERE (v.submission_a = ? OR v.submission_b = ?)"
        "   AND rec.state = 'finished'",
        (sid, sid),
    )
    first_game, last_game, played = cur.fetchone()

    return {
        "submissionId": sid,
        "username": cur.execute(
            "SELECT username FROM users WHERE id=?", (user_id,)).fetchone()[0],
        "track": track,
        "codeHash": digest,
        "sizeBytes": size,
        "language": language,
        "submittedAt": submitted_at,
        "isActive": bool(is_active),
        "frozen": frozen_at is not None,
        # The model this program carried (v11). **Size and hash only, never the
        # content and never `models.id`.**
        #
        # Size is meaningful contest information: a 60 MiB network and a 2 KiB
        # hand-written heuristic are two different answers to the same problem,
        # and every other part of a submission is already public. The hash lets
        # a spectator tell "same model" from "swapped it" without seeing the
        # bytes, which is what stops a quiet swap.
        #
        # `models.id` stays private: it is an internal key, and publishing it
        # would leak how many models the platform has ever stored.
        #
        # Both fields survive collection -- the row keeps hash and size when
        # the content is dropped -- so this reads the same before and after.
        "modelBytes": cur.execute(
            "SELECT size_bytes FROM models WHERE id=?",
            (model_id,)).fetchone()[0] if model_id is not None else 0,
        "modelHash": model_hash_of(cur, model_id),
        "games": games,
        "outcomes": outcomes,
        # Whatever the pack's judge named, with the platform's five removed:
        # those are `outcomes` above, and repeating them here would make a
        # client render "win" twice.
        "tags": tags,
        "firstGameAt": first_game,
        "lastGameAt": last_game,
        # A game can be settled outside this program's own counts if it was
        # written before L64 and never backfilled; the two numbers disagreeing
        # is worth being able to see.
        "gamesOnRecord": played,
    }

