-- v5 -> v6: per-player tag counts (L61).
--
-- Each outcome now carries `aTags` / `bTags`; the platform credits each list
-- to the player on that side and counts the phrases. Stored rather than
-- recomputed because the alternative is a json_each scan over every finished
-- game, which grows without bound.
--
-- The table starts empty on an upgraded database: older outcomes have no
-- tags, so there is nothing to backfill. A pack that wants history counted
-- would have to re-derive it from `versus_records.outcome`, which is possible
-- but is not something a migration should invent.
CREATE TABLE player_tags (
  user_id     INTEGER NOT NULL REFERENCES users(id),
  problem_id  TEXT    NOT NULL REFERENCES problems(id),
  track       TEXT    NOT NULL DEFAULT 'main',
  tag         TEXT    NOT NULL,
  count       INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, problem_id, track, tag)
);

CREATE INDEX player_tags_by_problem ON player_tags(problem_id, track, tag);
