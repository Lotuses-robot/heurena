"""Reading a pack directory into the database.

Split from `packs.py` (which is pure filesystem work) because this needs a
cursor. Loading is permissive about a pack it cannot read -- one bad problem
must not keep the platform from starting -- but refuses to load a pack whose
`endsAt` has moved, because L15 says that time is written once. The same rule
covers `tracks` (L48): a track that has matches cannot be deleted, so a change
to the list is refused rather than applied.

The fingerprint is allowed to change: editing a statement or fixing a judge is
normal, and the old ratings stand (B4a accepts that a versus problem's ladder
mixes rules across such an edit). A changed fingerprint is logged; a changed
`endsAt` or `tracks` is refused.
"""

from __future__ import annotations

import json
import logging
import os

from heurena_server.core import packs

log = logging.getLogger(__name__)

#: Players one evaluation can have. The reservation is sized for this, not for
#: the record's own count, because the gate admits evaluations before a record
#: exists -- and every versus game is two players.
MAX_PLAYERS = 2


def load_all(cur, *, root: str, now: str, on_loaded=None) -> list[str]:
    """Load every pack under `root`. Returns the ids that loaded.

    A pack that fails validation is skipped with an error in the log. Packs in
    the database that are no longer on disk are left untouched -- moving a
    directory out is not a delete request.

    `on_loaded` is how a problem type registers its time events. Passed in
    rather than imported because core must not know the types (模块划分 §五);
    `lifecycle` is the composition point that supplies it.

    A pack whose type fails to register is **skipped, not fatal**. That is not
    defensive programming: it is what lets the `engineering` kind ship in one
    batch and the type that answers for it in the next. Without the guard, one
    such pack in the directory would mean the server never starts.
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
        except _ImmutableChanged as exc:
            log.error("problem %s refused: %s", name, exc)
            continue
        if on_loaded is not None:
            try:
                on_loaded(cur, pack=pack, now=now)
            except Exception:
                # The row is in the database but nothing will ever fire its
                # events. Skipping the pack is the honest outcome: it is not
                # loaded, and the operator sees why. Raising here would take
                # every later problem down with it.
                log.exception(
                    "problem %s loaded but its type failed to register events",
                    name)
                continue
        loaded.append(pack.id)

    return loaded


class _ImmutableChanged(Exception):
    """A field that is written once was edited on disk."""


def admission_memory_mb(pack: packs.Pack, *, players: int) -> int:
    """What this pack reserves from the machine when one evaluation runs.

    `playerMemMb` per player plus the judge's own budget. **Not** a cgroup
    ceiling any more: since the isolate migration each player has its own box
    with its own `--cg-mem`, so there is no shared total to enforce. What is
    still needed is the admission question -- "how many evaluations fit at
    once" -- and that is this sum (`最终架构-isolate.md` §3.3).

    Stored in `problems.total_memory_mb`, which keeps its name but now means
    this reservation. The column is `NOT NULL`, nothing reads it yet (admission
    is not implemented), and dropping or renaming it is a schema change this
    step does not need.
    """
    return pack.limits["playerMemMb"] * players + pack.judge_mem_mb


def _upsert(cur, pack: packs.Pack, now: str) -> None:
    cur.execute("SELECT fingerprint, ends_at, tracks FROM problems WHERE id=?",
                (pack.id,))
    row = cur.fetchone()

    tracks_json = json.dumps(list(pack.tracks), ensure_ascii=False)
    memory_mb = admission_memory_mb(pack, players=MAX_PLAYERS)

    if row is None:
        cur.execute(
            "INSERT INTO problems (id,title,kind,statement_path,judge_path,"
            " starts_at,ends_at,total_memory_mb,"
            " tracks,fingerprint,loaded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                pack.id, pack.title, pack.kind, pack.statement_path,
                pack.judge_path, pack.starts_at, pack.ends_at,
                memory_mb, tracks_json, pack.fingerprint, now,
            ),
        )
        log.info("problem %s loaded", pack.id)
        return

    old_fingerprint, old_ends_at, old_tracks = row
    if old_ends_at != pack.ends_at:
        raise _ImmutableChanged(
            f"endsAt changed from {old_ends_at} to {pack.ends_at}; "
            "L15 says the end time is written once"
        )

    # Track ids, not the whole objects: renaming a track is harmless and is the
    # kind of edit that happens while writing a statement. Adding or removing
    # one is not -- existing matches and ratings name a track, and a comment
    # change would silently orphan them.
    if json.loads(old_tracks) != list(pack.tracks):
        old_ids = [t.get("id") for t in json.loads(old_tracks)]
        new_ids = [t["id"] for t in pack.tracks]
        if old_ids != new_ids:
            raise _ImmutableChanged(
                f"tracks changed from {old_ids} to {new_ids}; "
                "L48 says the track list is written once"
            )
        log.info("problem %s: a track was renamed or its rule edited; "
                 "ids are unchanged, so this is allowed", pack.id)

    if old_fingerprint != pack.fingerprint:
        log.warning(
            "problem %s changed on disk (fingerprint %s -> %s); "
            "existing ratings are untouched",
            pack.id, old_fingerprint[:12], pack.fingerprint[:12],
        )

    cur.execute(
        "UPDATE problems SET title=?,kind=?,statement_path=?,judge_path=?,"
        " starts_at=?,total_memory_mb=?,"
        " tracks=?,fingerprint=?,loaded_at=? WHERE id=?",
        (
            pack.title, pack.kind, pack.statement_path, pack.judge_path,
            pack.starts_at, memory_mb,
            tracks_json, pack.fingerprint, now, pack.id,
        ),
    )