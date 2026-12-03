-- v1 -> v2: tracks.
--
-- Every table that was unique "per problem" becomes unique "per problem per
-- track" (L48). Existing rows go to the `main` track, which is the name a
-- pack without a `tracks` field still gets -- so a database upgraded here and
-- a database created fresh from the schema files agree about what old data
-- means.
--
-- Three of the five changes are `ALTER TABLE ADD COLUMN`. `ratings` and
-- `rating_snapshots` change a primary key, which SQLite cannot do in place;
-- they are rebuilt. Foreign keys are off while this runs (migrations.py), so
-- dropping the old table cannot cascade anything.

ALTER TABLE problems ADD COLUMN tracks TEXT NOT NULL
  DEFAULT '[{"id":"main","name":"默认"}]';

ALTER TABLE submissions ADD COLUMN track TEXT NOT NULL DEFAULT 'main';
DROP INDEX submissions_one_active;
CREATE UNIQUE INDEX submissions_one_active
  ON submissions(user_id, problem_id, track) WHERE is_active = 1;

ALTER TABLE matches ADD COLUMN track TEXT NOT NULL DEFAULT 'main';
DROP INDEX matches_one_active_per_user;
CREATE UNIQUE INDEX matches_one_active_per_user
  ON matches(user_id, track) WHERE status IN ('queued','running');
CREATE INDEX matches_by_track ON matches(problem_id, track, status);

-- ratings: rebuild. The old table had a two-column primary key.
CREATE TABLE ratings_v2 (
  user_id     INTEGER NOT NULL REFERENCES users(id),
  problem_id  TEXT    NOT NULL REFERENCES problems(id),
  track       TEXT    NOT NULL DEFAULT 'main',
  value       INTEGER NOT NULL,
  updated_at  TEXT    NOT NULL,
  PRIMARY KEY (user_id, problem_id, track)
);
INSERT INTO ratings_v2 (user_id, problem_id, track, value, updated_at)
  SELECT user_id, problem_id, 'main', value, updated_at FROM ratings;
DROP TABLE ratings;
ALTER TABLE ratings_v2 RENAME TO ratings;

-- rating_snapshots: rebuild, same reason.
CREATE TABLE rating_snapshots_v2 (
  problem_id TEXT    NOT NULL REFERENCES problems(id),
  user_id    INTEGER NOT NULL REFERENCES users(id),
  track      TEXT    NOT NULL DEFAULT 'main',
  rating     INTEGER NOT NULL,
  rank       INTEGER NOT NULL,
  frozen_at  TEXT    NOT NULL,
  PRIMARY KEY (problem_id, user_id, track)
);
INSERT INTO rating_snapshots_v2
    (problem_id, user_id, track, rating, rank, frozen_at)
  SELECT problem_id, user_id, 'main', rating, rank, frozen_at
    FROM rating_snapshots;
DROP TABLE rating_snapshots;
ALTER TABLE rating_snapshots_v2 RENAME TO rating_snapshots;