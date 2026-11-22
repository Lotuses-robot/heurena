"""Who counts as a ranked player, as SQL.

Two queries decide which `ratings` rows belong on the ladder: the live one in
`versus.store` and the snapshot insert in `versus.advance`. They must give the
same answer. `docs/server-数据模型.md` §「已结束」records what happened the
last time they did not: the standings jumped at the moment the problem ended,
which is the one moment they become the final result and nobody can compare
them against the previous minute's.

The full rule has two halves:

  1. the player has finished at least one effective game on this problem;
  2. the player is not frozen (L22).

Half 1 is spelled out at each call site, because the two queries count games
with different surrounding SQL. Half 2 is identical in both, and it is the one
that changed most recently -- so it lives here, once.

`advance._pool` asks the same question from the other side: not "who may be
ranked" but "who may be drawn". Its query starts from `submissions`, so it
cannot use this fragment, but it must agree with it (L37: the pool is everyone
who has code and is not frozen).
"""

from __future__ import annotations

import re

_ALIAS = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def not_frozen_sql(rating_alias: str = "r") -> str:
    """`NOT EXISTS (...)` over `submissions`: this player is not frozen now.

    Frozen means the **active** row carries `frozen_at`. A resubmission inserts
    a fresh active row without it, so "resubmit to recover" (L22) needs no
    extra logic here -- and a player who was frozen in the past and has since
    resubmitted is *not* excluded. That is deliberate: the penalty is the
    current state, not a permanent mark. `store.active_submission` exposes the
    history separately as `ever_frozen` for the interface to show.

    Expected in a WHERE clause over `ratings`:

        WHERE ... AND {not_frozen_sql()}

    or as a join condition in a snapshot INSERT. `rating_alias` names the
    ratings table at the call site; it is interpolated, so it is checked
    rather than trusted.
    """
    if not _ALIAS.match(rating_alias):
        raise ValueError(f"not a SQL alias: {rating_alias!r}")
    return (
        f"NOT EXISTS ("
        f" SELECT 1 FROM submissions s"
        f" WHERE s.user_id = {rating_alias}.user_id"
        f"   AND s.problem_id = {rating_alias}.problem_id"
        f"   AND s.is_active = 1"
        f"   AND s.frozen_at IS NOT NULL)"
    )