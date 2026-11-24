"""Who counts as a ranked player, what their record is, as SQL.

Three queries have to agree about this, or the ladder moves when it should not:

* the live ladder (`versus.store.live_ladder`) -- who is on it, and each
  player's record on that track;
* the snapshot insert (`versus.advance._freeze_ended_tracks`) -- the same
  answers, copied so the final table says exactly what the last live one did;
* the pool (`versus.advance._pool`) -- who may be drawn, asked from the other
  side.

`docs/server-数据模型.md` §「已结束」records what happened the last time two of
them disagreed: the standings jumped at the moment the problem ended, which is
the one moment they become the final result and nobody can compare them
against the previous minute's.

The rule has two halves:

  1. the player has finished at least one effective game on this problem track;
  2. the player is not frozen (L22, per track -- L48).

Both live here. `_pool` cannot use them because its query starts from
`submissions` rather than `ratings`, but it must agree with them (L37: the pool
is everyone who has code and is not frozen).

**One definition of "effective".** `outcomes.effective_game_sql` says a game
counts when it finished and was not voided by a violation (L24). The record
columns below split the counting games into wins / losses / draws. A voided
game is in none of them -- it is not a loss for the person the opponent
blamed. `forfeits` is the separate column: games **this** player was blamed
for, which is a fact about him and not about the game's result.
"""

from __future__ import annotations

import re

from heurena_server.versus.rules import outcomes

_ALIAS = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _alias(name: str) -> str:
    if not _ALIAS.match(name):
        raise ValueError(f"not a SQL alias: {name!r}")
    return name


def _games_join(rating_alias: str) -> str:
    """The FROM body every record count starts with, for one ratings row."""
    r = _alias(rating_alias)
    return (
        f"FROM versus_records v"
        f"     JOIN records rec ON rec.id = v.record_id"
        f"     JOIN matches m ON m.id = v.match_id"
        f"    WHERE (v.player_a = {r}.user_id OR v.player_b = {r}.user_id)"
        f"      AND m.problem_id = {r}.problem_id"
        f"      AND m.track = {r}.track"
        f"      AND rec.state = 'finished'"
    )


def wins_sql(rating_alias: str = "r") -> str:
    """Effective games this player won from whichever side he was on."""
    r = _alias(rating_alias)
    return (
        f"(SELECT COUNT(*) {_games_join(r)}"
        f"    AND {outcomes.effective_game_sql('v.verdict')}"
        f"    AND ((v.verdict = 'a_win' AND v.player_a = {r}.user_id)"
        f"      OR (v.verdict = 'b_win' AND v.player_b = {r}.user_id)))"
    )


def losses_sql(rating_alias: str = "r") -> str:
    """Effective games this player lost."""
    r = _alias(rating_alias)
    return (
        f"(SELECT COUNT(*) {_games_join(r)}"
        f"    AND {outcomes.effective_game_sql('v.verdict')}"
        f"    AND ((v.verdict = 'b_win' AND v.player_a = {r}.user_id)"
        f"      OR (v.verdict = 'a_win' AND v.player_b = {r}.user_id)))"
    )


def draws_sql(rating_alias: str = "r") -> str:
    """Effective games that ended in a draw."""
    r = _alias(rating_alias)
    return (
        f"(SELECT COUNT(*) {_games_join(r)}"
        f"    AND v.verdict = 'draw')"
    )


def forfeits_sql(rating_alias: str = "r") -> str:
    """Games this player was blamed for (L24). Not a loss.

    The opponent's violation is a void game too, but it is not this player's
    forfeit -- counting it here would blame the wrong person.
    """
    r = _alias(rating_alias)
    return (
        f"(SELECT COUNT(*) {_games_join(r)}"
        f"    AND ((v.verdict = 'a_violation' AND v.player_a = {r}.user_id)"
        f"      OR (v.verdict = 'b_violation' AND v.player_b = {r}.user_id)))"
    )


def last_game_sql(rating_alias: str = "r") -> str:
    """When this player last finished a game on this track, or NULL."""
    r = _alias(rating_alias)
    return (
        f"(SELECT MAX(rec.finished_at) {_games_join(r)})"
    )


def last_submit_sql(rating_alias: str = "r") -> str:
    """When this player last submitted code on this track, or NULL.

    The **active** submission's timestamp, not the newest row in the table:
    `submitted_at` belongs to a submission, and only the active one is the
    thing the player is currently fighting with. A player who reverted to an
    older idea has a new active row with a new timestamp -- which is what
    "last submitted" should mean.

    A player with no active submission gets NULL. They cannot be in the pool
    without one, so on the live ladder this only shows up between a freeze and
    the ladder's next read.
    """
    r = _alias(rating_alias)
    return (
        f"(SELECT s.submitted_at FROM submissions s"
        f"   WHERE s.user_id = {r}.user_id"
        f"     AND s.problem_id = {r}.problem_id"
        f"     AND s.track = {r}.track"
        f"     AND s.is_active = 1)"
    )


def matches_played_sql(rating_alias: str = "r") -> str:
    """Matches this player started on this track.

    **Started**, not "played to the end": `running` counts, because it is being
    played right now. `cancelled` does not, because a match can only be
    cancelled before it starts (L18) -- it never became a match in the sense
    this number means.

    Counts matches this player **owned** (queued them). A match drawn
    passively -- someone else's match, where this player was the opponent --
    is not in this number, because `matches.user_id` is the owner. Both counts
    are honest; this is the one the interface labels "matches started".
    """
    r = _alias(rating_alias)
    return (
        f"(SELECT COUNT(*) FROM matches m"
        f"    WHERE m.user_id = {r}.user_id"
        f"      AND m.problem_id = {r}.problem_id"
        f"      AND m.track = {r}.track"
        f"      AND m.status IN ('running','finished','aborted'))"
    )


def not_frozen_sql(rating_alias: str = "r") -> str:
    """`NOT EXISTS (...)` over `submissions`: this player is not frozen now.

    Frozen means the **active** row carries `frozen_at`. A resubmission inserts
    a fresh active row without it, so "resubmit to recover" (L22) needs no
    extra logic here -- and a player who was frozen in the past and has since
    resubmitted is *not* excluded. That is deliberate: the penalty is the
    current state, not a permanent mark. `store.active_submission` exposes the
    history separately as `ever_frozen` for the interface to show.

    **Scoped to the rating's track.** A freeze on the human track must not
    remove the same person from the AI ladder; the subquery compares `track`
    to the ratings row's, so each track is judged by its own submission.

    Expected in a WHERE clause over `ratings`:

        WHERE ... AND {not_frozen_sql()}

    or as a join condition in a snapshot INSERT.
    """
    r = _alias(rating_alias)
    return (
        f"NOT EXISTS ("
        f" SELECT 1 FROM submissions s"
        f" WHERE s.user_id = {r}.user_id"
        f"   AND s.problem_id = {r}.problem_id"
        f"   AND s.track = {r}.track"
        f"   AND s.is_active = 1"
        f"   AND s.frozen_at IS NOT NULL)"
    )


def effective_games_sql(rating_alias: str = "r") -> str:
    """A scalar subquery: effective games this player finished on this track.

    Kept for the places that need a bare count (the tests, and any query that
    does not want the split). The ladder itself uses wins/losses/draws, and
    reports their sum -- because `gamesPlayed` **is** that sum, and storing the
    total beside its parts is the kind of duplicate that drifts.

    Expects `ratings r` in the enclosing FROM.
    """
    r = _alias(rating_alias)
    return f"(SELECT COUNT(*) {_games_join(r)}" \
           f"    AND {outcomes.effective_game_sql('v.verdict')})"


def in_pool_sql(rating_alias: str = "r") -> str:
    """`EXISTS (...)`: this player has an active, unfrozen submission.

    **This is the ladder's membership rule since L64.** A new player who has
    submitted but not played still belongs on the ladder -- at 1500, 0-0 --
    because "I am in this contest" is what submitting means. The old rule
    ("must have finished an effective game") hid them, which made a freshly
    populated track look empty.

    A frozen submission does not count: freezing removes the player from the
    pool until they resubmit, and the ladder follows the pool (L46).
    """
    r = _alias(rating_alias)
    return (
        f"EXISTS (SELECT 1 FROM submissions s"
        f"         WHERE s.user_id = {r}.user_id"
        f"           AND s.problem_id = {r}.problem_id"
        f"           AND s.track = {r}.track"
        f"           AND s.is_active = 1"
        f"           AND s.frozen_at IS NULL)"
    )


def has_effective_game_sql(rating_alias: str = "r") -> str:
    """`EXISTS (...)`: this player belongs on the track's ladder at all.

    A rating of 1500 means either "never played" or "played badly and lost it
    all"; showing the first as a rank would fill the ladder with people who
    are not playing.

    Same question as `effective_games_sql(...) > 0`, but `EXISTS` lets the
    query stop at the first row instead of counting every one -- and the
    ladder asks this for every rating row, every request.
    """
    r = _alias(rating_alias)
    return (
        f"EXISTS ("
        f" SELECT 1 FROM versus_records v"
        f"   JOIN records rec ON rec.id = v.record_id"
        f"   JOIN matches m ON m.id = v.match_id"
        f"  WHERE (v.player_a = {r}.user_id OR v.player_b = {r}.user_id)"
        f"    AND m.problem_id = {r}.problem_id"
        f"    AND m.track = {r}.track"
        f"    AND rec.state = 'finished'"
        f"    AND {outcomes.effective_game_sql('v.verdict')})"
    )