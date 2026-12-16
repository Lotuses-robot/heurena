-- v12 -> v13: `evaluation_failed` becomes a real state, and the system-test
-- deadline column is removed.
--
-- Three changes to engineering's tables:
--
--   * `engineering_case_results.verdict` gains `evaluation_failed`;
--   * `engineering_submissions.status` gains the terminal `evaluation_failed`;
--   * `engineering_problem_state.system_test_deadline_at` is dropped (X46 was
--     abolished: the system test runs to natural completion).
--
-- SQLite cannot alter a CHECK in place, so the tables are rebuilt
-- (CREATE new / COPY / DROP old / RENAME), the same pattern as 012 for
-- `problems.kind`. Foreign keys are off for the whole migration run, and the
-- child tables (`engineering_case_results`, `engineering_submission_stats`,
-- `engineering_jobs`) point at the same `engineering_submissions` name after
-- the rename, so nothing is orphaned.
--
-- Each old table is created with `IF NOT EXISTS` first: a database that never
-- had engineering tables gets the pre-v13 shape, copies zero rows, and ends
-- with the new shape either way.
--
-- Column order and defaults match `engineering/schema.sql` exactly so an
-- upgraded database and a fresh one are indistinguishable.

CREATE TABLE IF NOT EXISTS engineering_submissions (
  id            INTEGER PRIMARY KEY,
  user_id       INTEGER NOT NULL REFERENCES users(id),
  problem_id    TEXT    NOT NULL REFERENCES problems(id),
  track         TEXT    NOT NULL,
  code          TEXT    NOT NULL,
  code_hash     TEXT    NOT NULL,
  size_bytes    INTEGER NOT NULL,
  language      TEXT    NOT NULL,
  submitted_at  TEXT    NOT NULL,
  status        TEXT    NOT NULL,
  cases_done    INTEGER NOT NULL DEFAULT 0,
  cases_failed  INTEGER NOT NULL DEFAULT 0,
  score         INTEGER NOT NULL DEFAULT 0,
  st_status       TEXT,
  st_cases_done   INTEGER,
  st_cases_failed INTEGER,
  st_score        INTEGER,
  compile_error   TEXT,
  CHECK (status IN ('evaluating','done','compile_failed')),
  CHECK (st_status IS NULL OR st_status IN ('pending','running','done'))
);

CREATE TABLE engineering_submissions_v13 (
  id            INTEGER PRIMARY KEY,
  user_id       INTEGER NOT NULL REFERENCES users(id),
  problem_id    TEXT    NOT NULL REFERENCES problems(id),
  track         TEXT    NOT NULL,
  code          TEXT    NOT NULL,
  code_hash     TEXT    NOT NULL,
  size_bytes    INTEGER NOT NULL,
  language      TEXT    NOT NULL,
  submitted_at  TEXT    NOT NULL,
  status        TEXT    NOT NULL,
  cases_done    INTEGER NOT NULL DEFAULT 0,
  cases_failed  INTEGER NOT NULL DEFAULT 0,
  score         INTEGER NOT NULL DEFAULT 0,
  st_status       TEXT,
  st_cases_done   INTEGER,
  st_cases_failed INTEGER,
  st_score        INTEGER,
  compile_error   TEXT,
  CHECK (status IN ('evaluating','done','compile_failed','evaluation_failed')),
  CHECK (st_status IS NULL OR st_status IN ('pending','running','done'))
);

INSERT INTO engineering_submissions_v13
    (id, user_id, problem_id, track, code, code_hash, size_bytes, language,
     submitted_at, status, cases_done, cases_failed, score,
     st_status, st_cases_done, st_cases_failed, st_score, compile_error)
  SELECT id, user_id, problem_id, track, code, code_hash, size_bytes, language,
         submitted_at, status, cases_done, cases_failed, score,
         st_status, st_cases_done, st_cases_failed, st_score, compile_error
    FROM engineering_submissions;

DROP TABLE engineering_submissions;

ALTER TABLE engineering_submissions_v13 RENAME TO engineering_submissions;

CREATE INDEX engineering_submissions_by_user
  ON engineering_submissions(user_id, problem_id, track, id DESC);
CREATE INDEX engineering_submissions_by_problem
  ON engineering_submissions(problem_id, track, id DESC);

CREATE TABLE IF NOT EXISTS engineering_case_results (
  submission_id INTEGER NOT NULL
                REFERENCES engineering_submissions(id) ON DELETE CASCADE,
  phase         TEXT    NOT NULL,
  case_index    INTEGER NOT NULL,
  verdict       TEXT    NOT NULL,
  score         INTEGER NOT NULL,
  CHECK (phase IN ('contest','system')),
  CHECK (verdict IN ('ok','failed')),
  PRIMARY KEY (submission_id, phase, case_index)
);

CREATE TABLE engineering_case_results_v13 (
  submission_id INTEGER NOT NULL
                REFERENCES engineering_submissions(id) ON DELETE CASCADE,
  phase         TEXT    NOT NULL,
  case_index    INTEGER NOT NULL,
  verdict       TEXT    NOT NULL,
  score         INTEGER NOT NULL,
  CHECK (phase IN ('contest','system')),
  CHECK (verdict IN ('ok','failed','evaluation_failed')),
  PRIMARY KEY (submission_id, phase, case_index)
);

INSERT INTO engineering_case_results_v13
    (submission_id, phase, case_index, verdict, score)
  SELECT submission_id, phase, case_index, verdict, score
    FROM engineering_case_results;

DROP TABLE engineering_case_results;

ALTER TABLE engineering_case_results_v13 RENAME TO engineering_case_results;

CREATE TABLE IF NOT EXISTS engineering_submission_stats (
  submission_id INTEGER NOT NULL
                REFERENCES engineering_submissions(id) ON DELETE CASCADE,
  phase         TEXT    NOT NULL,
  tag           TEXT    NOT NULL,
  count         INTEGER NOT NULL DEFAULT 0,
  CHECK (phase IN ('contest','system')),
  PRIMARY KEY (submission_id, phase, tag)
);

CREATE TABLE IF NOT EXISTS engineering_final (
  problem_id    TEXT    NOT NULL REFERENCES problems(id),
  track         TEXT    NOT NULL,
  user_id       INTEGER NOT NULL REFERENCES users(id),
  rank          INTEGER NOT NULL,
  score         INTEGER NOT NULL,
  submission_id INTEGER NOT NULL REFERENCES engineering_submissions(id),
  cases_failed  INTEGER NOT NULL,
  frozen_at     TEXT    NOT NULL,
  PRIMARY KEY (problem_id, track, user_id)
);

CREATE TABLE IF NOT EXISTS engineering_jobs (
  submission_id INTEGER NOT NULL
                REFERENCES engineering_submissions(id) ON DELETE CASCADE,
  record_id     INTEGER NOT NULL UNIQUE REFERENCES records(id),
  case_index    INTEGER NOT NULL,
  phase         TEXT    NOT NULL,
  PRIMARY KEY (submission_id, phase, case_index),
  CHECK (phase IN ('contest','system'))
);

CREATE INDEX IF NOT EXISTS engineering_jobs_in_flight
  ON engineering_jobs(submission_id, phase);

CREATE TABLE IF NOT EXISTS engineering_problem_state (
  problem_id              TEXT PRIMARY KEY REFERENCES problems(id),
  phase                   TEXT NOT NULL,
  system_test_started_at  TEXT,
  system_test_done_at     TEXT,
  system_test_deadline_at TEXT,
  CHECK (phase IN ('ending','ended'))
);

CREATE TABLE engineering_problem_state_v13 (
  problem_id              TEXT PRIMARY KEY REFERENCES problems(id),
  phase                   TEXT NOT NULL,
  system_test_started_at  TEXT,
  system_test_done_at     TEXT,
  CHECK (phase IN ('ending','ended'))
);

INSERT INTO engineering_problem_state_v13
    (problem_id, phase, system_test_started_at, system_test_done_at)
  SELECT problem_id, phase, system_test_started_at, system_test_done_at
    FROM engineering_problem_state;

DROP TABLE engineering_problem_state;

ALTER TABLE engineering_problem_state_v13 RENAME TO engineering_problem_state;
