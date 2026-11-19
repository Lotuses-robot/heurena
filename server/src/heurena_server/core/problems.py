"""Reading a pack directory into the database.

Split from `packs.py` (which is pure filesystem work) because this needs a
cursor. Loading is permissive about a pack it cannot read -- one bad problem
must not keep the platform from starting -- but refuses to load a pack whose
`endsAt` has moved, because L15 says that time is written once.

The fingerprint is allowed to change: editing a statement or fixing a judge is
normal, and the old ratings stand (B4a accepts that a versus problem's ladder
mixes rules across such an edit). A changed fingerprint is logged; a changed
`endsAt` is refused.
"""

from __future__ import annotations

import logging
import os

from heurena_server.core import packs

log = logging.getLogger(__name__)


def load_all(cur, *, root: str, now: str) -> list[str]:
    """Load every pack under `root`. Returns the ids that loaded.

    A pack that fails validation is skipped with an error in the log. Packs in
    the database that are no longer on disk are left untouched -- moving a
    directory out is not a delete request.
    """
    loaded = []
    if not os.path.isdir(root):
        log.error("problems directory %s does not exist", root)
        return loaded

    for name in sorted(os.listdir(root)):
        directory = os.path.join(root, name)
        if not os.path.isdir(directory):
            continue
        try:
            pack = packs.load_pack(directory)
        except packs.LoadError as exc:
            log.error("problem %s skipped: %s", name, exc)
            continue
        except Exception:
            # A crash here would take every later problem with it, and the
            # whole server would start with no problems at all. §2.3 says one
            # bad pack is skipped; that promise has to hold for a malformed
            # value the validator did not anticipate, too.
            log.exception("problem %s skipped: unexpected error while loading", name)
            continue
        try:
            _upsert(cur, pack, now)
        except _EndsAtChanged as exc:
            log.error("problem %s refused: %s", name, exc)
            continue
        loaded.append(pack.id)

    return loaded


class _EndsAtChanged(Exception):
    pass


def _upsert(cur, pack: packs.Pack, now: str) -> None:
    cur.execute("SELECT fingerprint, ends_at FROM problems WHERE id=?", (pack.id,))
    row = cur.fetchone()

    if row is None:
        cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,estimated_duration_ms,total_memory_mb,"
            " fingerprint,loaded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                pack.id, pack.title, pack.kind, pack.statement_path,
                pack.judge_path, pack.starts_at, pack.ends_at,
                pack.estimated_duration_ms, pack.total_memory_mb,
                pack.fingerprint, now,
            ),
        )
        log.info("problem %s loaded", pack.id)
        return

    old_fingerprint, old_ends_at = row
    if old_ends_at != pack.ends_at:
        raise _EndsAtChanged(
            f"endsAt changed from {old_ends_at} to {pack.ends_at}; "
            "L15 says the end time is written once"
        )

    if old_fingerprint != pack.fingerprint:
        log.warning(
            "problem %s changed on disk (fingerprint %s -> %s); "
            "existing ratings are untouched",
            pack.id, old_fingerprint[:12], pack.fingerprint[:12],
        )

    cur.execute(
        "UPDATE problems SET title=?,kind=?,statement_path=?,judge_path=?,"
        " starts_at=?,estimated_duration_ms=?,total_memory_mb=?,"
        " fingerprint=?,loaded_at=? WHERE id=?",
        (
            pack.title, pack.kind, pack.statement_path, pack.judge_path,
            pack.starts_at, pack.estimated_duration_ms, pack.total_memory_mb,
            pack.fingerprint, now, pack.id,
        ),
    )