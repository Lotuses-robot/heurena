-- versus: everything that only makes sense for two-player matches.
--
-- Applied after core/schema.sql and dispatch/schema.sql: versus_records
-- references records(id), and everything references problems(id) and users(id).
--
-- Nothing in core or dispatch may reference these tables (see
-- docs/server-模块划分.md §五).

-- One row per submission. The history is kept: when something goes wrong,
-- "what did he submit at the time" is worth having.
CREATE TABLE submissions (
  id           INTEGER PRIMARY KEY,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  problem_id   TEXT    NOT NULL REFERENCES problems(id),
  code         TEXT    NOT NULL,
  submitted_at TEXT    NOT NULL,
  is_active    INTEGER NOT NULL DEFAULT 1,
  frozen_at    TEXT
);

-- L2: one active submission per person per problem. A partial unique index is
-- what enforces it; the application never has to check.
CREATE UNIQUE INDEX submissions_one_active
  ON submissions(user_id, problem_id) WHERE is_active = 1;

-- One person's rating on one problem (L37: one pool per problem).
CREATE TABLE ratings (
  user_id     INTEGER NOT NULL REFERENCES users(id),
  problem_id  TEXT    NOT NULL REFERENCES problems(id),
  value       INTEGER NOT NULL,
  updated_at  TEXT    NOT NULL,
  PRIMARY KEY (user_id, problem_id)
);

-- One request to play ten games (L5).
CREATE TABLE matches (
  id           INTEGER PRIMARY KEY,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  problem_id   TEXT    NOT NULL REFERENCES problems(id),
  status       TEXT    NOT NULL,
  queued_at    TEXT    NOT NULL,           -- the FIFO key
  started_at   TEXT,
  finished_at  TEXT,
  games_target INTEGER NOT NULL,
  end_reason   TEXT,
  CHECK (status IN ('queued','running','finished','aborted','cancelled'))
);

-- One person may have at most one match queued or running, across all
-- problems (已定). The partial index is the enforcement.
CREATE UNIQUE INDEX matches_one_active_per_user
  ON matches(user_id) WHERE status IN ('queued','running');

CREATE INDEX matches_queue ON matches(status, queued_at, id);

-- The versus half of a game. `records` holds the dispatch state; this holds
-- what the game was and how it ended.
--
-- submission ids are deliberately absent: the code that was run is already in
-- records.files, and submissions is immutable history, so the id would be a
-- second copy of the same fact (docs/server-数据模型.md §2.3).
CREATE TABLE versus_records (
  record_id      INTEGER PRIMARY KEY REFERENCES records(id),
  match_id       INTEGER NOT NULL REFERENCES matches(id),
  game_index     INTEGER NOT NULL,          -- counts games created, voided included
  player_a       INTEGER NOT NULL REFERENCES users(id),  -- a / b are side labels
  player_b       INTEGER NOT NULL REFERENCES users(id),

  outcome        TEXT,                      -- the judge's answer, verbatim, <= 1 MB
  verdict        TEXT GENERATED ALWAYS AS
                   (json_extract(outcome, '$.result')) VIRTUAL,

  -- Ratings at the moment of settlement. Not derivable afterwards: later games
  -- move the rating, so "what was he on then" has to be recorded now.
  rating_a_before INTEGER,
  rating_a_after  INTEGER,
  rating_b_before INTEGER,
  rating_b_after  INTEGER,

  CHECK (outcome IS NULL OR json_valid(outcome)),
  CHECK (verdict IS NULL OR verdict IN
         ('a_win','b_win','draw','a_violation','b_violation'))
);

CREATE INDEX versus_records_by_match ON versus_records(match_id, record_id);
CREATE INDEX versus_records_verdict ON versus_records(verdict);
CREATE INDEX versus_records_by_player_a ON versus_records(player_a, record_id);
CREATE INDEX versus_records_by_player_b ON versus_records(player_b, record_id);

-- The frozen ladder, copied at the moment a problem ends (L14).
-- Its existence is what "the problem has ended" means.
CREATE TABLE rating_snapshots (
  problem_id TEXT    NOT NULL REFERENCES problems(id),
  user_id    INTEGER NOT NULL REFERENCES users(id),
  rating     INTEGER NOT NULL,
  rank       INTEGER NOT NULL,
  frozen_at  TEXT    NOT NULL,
  PRIMARY KEY (problem_id, user_id)
);