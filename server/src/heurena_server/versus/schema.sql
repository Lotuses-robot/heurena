-- versus: everything that only makes sense for two-player matches.
--
-- Applied after core/schema.sql and dispatch/schema.sql: versus_records
-- references records(id), and everything references problems(id) and users(id).
--
-- Nothing in core or dispatch may reference these tables (see
-- docs/server-模块划分.md §五).

-- A submission's optional `model.bin` (v11). Its own table because it is up to
-- 64 MiB of bytes, and putting that on the submission row would make every
-- `SELECT code` a 64 MiB read. `hash` is sha256 of the content, for the player
-- to compare; `id` is the foreign key `submissions.model_id` points at.
--
-- **Rows are never deleted.** Collection sets `content = NULL` and keeps `id`,
-- `hash` and `size_bytes`, so the reference stays valid and the interface can
-- still say what the model was. See migrations/011_models.sql for the full
-- reasoning, including why the quota lives on the submission.
CREATE TABLE IF NOT EXISTS models (
  id         INTEGER PRIMARY KEY,
  hash       TEXT    NOT NULL UNIQUE,
  content    BLOB,
  size_bytes INTEGER NOT NULL,
  created_at TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS models_with_content ON models(id) WHERE content IS NOT NULL;

-- One row per submission. The history is kept: when something goes wrong,
-- "what did he submit at the time" is worth having.
--
-- `track` is which contest on the problem this code competes in (L48). One
-- person has at most one active submission **per track**: AI-track code and
-- human-track code are separate entries and replacing one leaves the other.
CREATE TABLE IF NOT EXISTS submissions (
  id           INTEGER PRIMARY KEY,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  problem_id   TEXT    NOT NULL REFERENCES problems(id),
  track        TEXT    NOT NULL DEFAULT 'main',
  code         TEXT    NOT NULL,
  -- sha256 of `code`, and its length in UTF-8 bytes. Both are functions of a
  -- column that never changes, so storing them cannot drift; they exist so
  -- the games feed can name a program without reading its source (v8).
  code_hash    TEXT,
  size_bytes   INTEGER,
  -- The language the source is written in (v9). Every row before v9 is
  -- Python, which is what the default states. Read by name only: the server
  -- never interprets the source itself.
  language     TEXT    NOT NULL DEFAULT 'python',
  -- The optional model.bin this submission carries (v11), and how much upload
  -- quota this row paid for it. `model_bytes` is on the submission, not
  -- derived from `models`, because quota is charged per submission and never
  -- refunded -- summing the models would silently deduplicate.
  --
  -- `model_bytes` is NOT NULL DEFAULT 0, so a row written before v11 (or one
  -- that reused the previous model) pays nothing, which is the truth.
  model_id     INTEGER REFERENCES models(id),
  model_bytes  INTEGER NOT NULL DEFAULT 0,
  submitted_at TEXT    NOT NULL,
  is_active    INTEGER NOT NULL DEFAULT 1,
  frozen_at    TEXT
);

-- L2: one active submission per person per problem per track. A partial
-- unique index is what enforces it; the application never has to check.
CREATE UNIQUE INDEX IF NOT EXISTS submissions_one_active
  ON submissions(user_id, problem_id, track) WHERE is_active = 1;

-- The quota query sums `model_bytes` for one (user, problem); this keeps it a
-- range scan over that player's rows rather than a table scan.
CREATE INDEX IF NOT EXISTS submissions_model_bytes ON submissions(user_id, problem_id);

-- The rows the startup backfill has not filled in yet (v8). Partial, so a
-- database with no NULLs pays nothing to keep it.
CREATE INDEX IF NOT EXISTS submissions_missing_digest
  ON submissions(id) WHERE code_hash IS NULL;

-- One person's rating on one problem in one track (L37, L48).
CREATE TABLE IF NOT EXISTS ratings (
  user_id     INTEGER NOT NULL REFERENCES users(id),
  problem_id  TEXT    NOT NULL REFERENCES problems(id),
  track       TEXT    NOT NULL DEFAULT 'main',
  value       INTEGER NOT NULL,
  updated_at  TEXT    NOT NULL,
  PRIMARY KEY (user_id, problem_id, track)
);

-- One request to play ten games (L5).
CREATE TABLE IF NOT EXISTS matches (
  id           INTEGER PRIMARY KEY,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  problem_id   TEXT    NOT NULL REFERENCES problems(id),
  track        TEXT    NOT NULL DEFAULT 'main',
  status       TEXT    NOT NULL,
  queued_at    TEXT    NOT NULL,           -- the FIFO key
  started_at   TEXT,
  finished_at  TEXT,
  games_target INTEGER NOT NULL,
  end_reason   TEXT,
  CHECK (status IN ('queued','running','finished','aborted','cancelled'))
);

-- One person may have at most one match queued or running **per track**,
-- across all problems (L48: two tracks may run at once). The partial index is
-- the enforcement.
CREATE UNIQUE INDEX IF NOT EXISTS matches_one_active_per_user
  ON matches(user_id, track) WHERE status IN ('queued','running');

CREATE INDEX IF NOT EXISTS matches_queue ON matches(status, queued_at, id);
-- The gate and the pool both ask "how many running on this (problem, track)".
CREATE INDEX IF NOT EXISTS matches_by_track ON matches(problem_id, track, status);

-- The versus half of a game. `records` holds the dispatch state; this holds
-- what the game was and how it ended.
--
-- submission ids are deliberately absent: the code that was run is already in
-- records.files, and submissions is immutable history, so the id would be a
-- second copy of the same fact (docs/server-数据模型.md §2.3).
CREATE TABLE IF NOT EXISTS versus_records (
  record_id      INTEGER PRIMARY KEY REFERENCES records(id),
  match_id       INTEGER NOT NULL REFERENCES matches(id),
  game_index     INTEGER NOT NULL,          -- counts games created, voided included
  player_a       INTEGER NOT NULL REFERENCES users(id),  -- a / b are side labels
  player_b       INTEGER NOT NULL REFERENCES users(id),

  -- Which program each side ran (L64). A reference, not a copy: the code is
  -- read back from `submissions` when the game is dispatched.
  submission_a   INTEGER REFERENCES submissions(id),
  submission_b   INTEGER REFERENCES submissions(id),

  outcome        TEXT,                      -- the judge's answer, verbatim, <= 1 MB
  verdict        TEXT GENERATED ALWAYS AS
                   (json_extract(outcome, '$.result')) VIRTUAL,
  -- L60: `reason` is required in the outcome, and counting it is how an
  -- organiser sees whether games end by play or by failure. Indexed below.
  reason         TEXT GENERATED ALWAYS AS
                   (json_extract(outcome, '$.reason')) VIRTUAL,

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

CREATE INDEX IF NOT EXISTS versus_records_by_match ON versus_records(match_id, record_id);
CREATE INDEX IF NOT EXISTS versus_records_verdict ON versus_records(verdict);
CREATE INDEX IF NOT EXISTS versus_records_reason ON versus_records(reason);
CREATE INDEX IF NOT EXISTS versus_records_by_submission_a ON versus_records(submission_a);
CREATE INDEX IF NOT EXISTS versus_records_by_submission_b ON versus_records(submission_b);
CREATE INDEX IF NOT EXISTS versus_records_by_player_a ON versus_records(player_a, record_id);
CREATE INDEX IF NOT EXISTS versus_records_by_player_b ON versus_records(player_b, record_id);

-- The frozen ladder, copied at the moment a problem track ends (L14, L48).
-- Its existence is what "this track has ended" means.
--
-- The record columns are copied rather than recomputed: they are part of the
-- standings a player earned at that moment, and the live numbers keep changing
-- after the freeze (games can still be played, L14). A frozen row that dropped
-- them would make the final table say less than the live one.
--
-- `games_played` is **not** stored: it is wins + losses + draws, and a total
-- kept beside its parts is a second copy that can disagree with them. The api
-- adds them up when it builds the payload.
CREATE TABLE IF NOT EXISTS rating_snapshots (
  problem_id   TEXT    NOT NULL REFERENCES problems(id),
  user_id      INTEGER NOT NULL REFERENCES users(id),
  track        TEXT    NOT NULL DEFAULT 'main',
  rating       INTEGER NOT NULL,
  rank         INTEGER NOT NULL,
  wins         INTEGER NOT NULL DEFAULT 0,
  losses       INTEGER NOT NULL DEFAULT 0,
  draws        INTEGER NOT NULL DEFAULT 0,
  forfeits     INTEGER NOT NULL DEFAULT 0,
  matches_played INTEGER NOT NULL DEFAULT 0,
  last_game_at TEXT,
  last_submit_at TEXT,
  -- The program that was current at the freeze, and its own record (L64).
  submission_id INTEGER,
  code_hash     TEXT,
  -- The language of the program that was current at the freeze (v10). Copied
  -- rather than joined for the same reason `code_hash` is: the snapshot has
  -- to answer "what did this player end on" from itself.
  language      TEXT,
  cur_wins      INTEGER NOT NULL DEFAULT 0,
  cur_losses    INTEGER NOT NULL DEFAULT 0,
  cur_draws     INTEGER NOT NULL DEFAULT 0,
  frozen_at    TEXT    NOT NULL,
  PRIMARY KEY (problem_id, user_id, track)
);
-- L64: per-submission counts. One row per (program, word).
--
-- Two vocabularies share this table and are counted separately, never derived
-- from each other:
--
--   win / loss / draw / no_contest   the platform's outcome words, from the
--                                    five-value contract (L38)
--   black_win / white_lose / ...     the pack's words, whatever its judge
--                                    chooses to name (L61)
--
-- Keyed on the submission, not the person: rating belongs to a player (L1),
-- performance belongs to the program they submitted. A player who rewrote
-- their engine five times has five records here, and the ladder can show
-- both the person's total and the current program's.
CREATE TABLE IF NOT EXISTS submission_stats (
  submission_id INTEGER NOT NULL REFERENCES submissions(id),
  tag           TEXT    NOT NULL,
  count         INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (submission_id, tag)
);

CREATE INDEX IF NOT EXISTS submission_stats_by_tag ON submission_stats(tag);
