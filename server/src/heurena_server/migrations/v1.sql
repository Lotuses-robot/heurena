-- The schema as it stood before tracks (v1). Frozen on 2026-11-23.
--
-- Never edit this file. It exists so the upgrade path can be tested against
-- a database that really looked like v1, rather than against whatever the
-- current schema files happen to say (see server/tests/test_migrations.py).

-- core: everything that is not about an evaluation.
--
-- Applied first. dispatch/records references problems(id), so this file must
-- run before dispatch/schema.sql.

CREATE TABLE users (
  id            INTEGER PRIMARY KEY,
  username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  is_admin      INTEGER NOT NULL DEFAULT 0,
  created_at    TEXT NOT NULL
);

CREATE TABLE invites (
  code       TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  used_by    INTEGER REFERENCES users(id),
  used_at    TEXT
);

CREATE TABLE sessions (
  token_hash   TEXT PRIMARY KEY,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  created_at   TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  expires_at   TEXT NOT NULL
);

CREATE TABLE problems (
  id                    TEXT PRIMARY KEY,
  title                 TEXT NOT NULL,
  kind                  TEXT NOT NULL,
  statement_path        TEXT NOT NULL,
  judge_path            TEXT NOT NULL,
  starts_at             TEXT NOT NULL,
  ends_at               TEXT NOT NULL,
  estimated_duration_ms INTEGER NOT NULL,
  total_memory_mb       INTEGER NOT NULL,
  fingerprint           TEXT NOT NULL,
  loaded_at             TEXT NOT NULL,
  CHECK (kind IN ('versus'))
);

CREATE TABLE sandboxes (
  token_hash   TEXT PRIMARY KEY,
  label        TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  last_poll_at TEXT
);
-- Login lookup goes by primary key; these serve cleanup and "my sessions".
CREATE INDEX sessions_by_user ON sessions(user_id);
CREATE INDEX sessions_expiry ON sessions(expires_at);

-- dispatch: the evaluation primitive.
--
-- Applied after core/schema.sql (records.problem_id references problems.id)
-- and before versus/schema.sql (versus_records references records.id).
--
-- This file contains no column that only one problem type would understand.
-- `files`, `players` and `seed` are written by the problem type when it creates
-- a record and are handed back unchanged by /api/sandbox/work.

CREATE TABLE records (
  id             INTEGER PRIMARY KEY,
  problem_id     TEXT    NOT NULL REFERENCES problems(id),
  seed           TEXT    NOT NULL,

  -- What this evaluation runs. Written at create time by the problem type.
  files          TEXT    NOT NULL,           -- JSON: {filename: source code}
  players        INTEGER NOT NULL,           -- concurrent player limit (S58)

  -- Dispatch state machine.
  state          TEXT    NOT NULL,           -- created / dispatched / finished
  key            TEXT,                       -- the current dispatch's identity
  sandbox_token  TEXT,                       -- which machine has it
  dispatched_at  TEXT,
  deadline_at    TEXT,                       -- dispatched_at + wallMs + grace
  dispatches     INTEGER NOT NULL DEFAULT 0, -- how many times it was handed out

  created_at     TEXT    NOT NULL,
  finished_at    TEXT,

  CHECK (state IN ('created','dispatched','finished'))
);

-- A unique key is what makes `finish` idempotent: the second arrival of the
-- same key matches a row that is no longer 'dispatched'.
CREATE UNIQUE INDEX records_key ON records(key) WHERE key IS NOT NULL;

-- The dispatch query and the expiry sweep.
CREATE INDEX records_dispatchable ON records(state, created_at, id)
  WHERE state = 'created';
CREATE INDEX records_deadline ON records(deadline_at)
  WHERE state = 'dispatched';

-- A sandbox refused this evaluation recently; do not offer it to that machine
-- again until the cooldown passes (对接报告 §2.6). Lives here, not in core,
-- because it is about dispatch -- the refusal is an answer to /work.
CREATE TABLE refusals (
  sandbox_token TEXT    NOT NULL,
  record_id     INTEGER NOT NULL REFERENCES records(id),
  refused_at    TEXT    NOT NULL,
  detail        TEXT,
  PRIMARY KEY (sandbox_token, record_id, refused_at)
);

-- No index on refusals: the primary key is exactly the lookup column order
-- (sandbox_token, record_id, refused_at), so a second index would be dead.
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