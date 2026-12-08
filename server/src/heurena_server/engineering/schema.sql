-- engineering: everything that only makes sense for "submit and be scored".
--
-- Applied after core/schema.sql, dispatch/schema.sql and versus/schema.sql:
-- every table here references problems(id) and users(id), and
-- engineering_jobs references records(id). Nothing in core, dispatch or versus
-- may reference these tables (docs/server-模块划分.md §五).
--
-- The shape is fixed by docs/06-工程题/契约-工程题接口.md §十一 and
-- docs/06-工程题/规格-engineering包.md §一. Where the two differ the spec wins
-- and says why.

-- One row per submission, and **every submission is kept and evaluated**.
-- There is no `is_active` and no `frozen_at` (X9): versus's "one fighting
-- program, replaced on resubmit" is a versus concept, not a platform one. A
-- player who submits twenty times owns twenty rows and twenty evaluations,
-- and only the last non-CE one is on the ladder (X16) -- which is a query,
-- not a column.
CREATE TABLE IF NOT EXISTS engineering_submissions (
  id            INTEGER PRIMARY KEY,
  user_id       INTEGER NOT NULL REFERENCES users(id),
  problem_id    TEXT    NOT NULL REFERENCES problems(id),
  track         TEXT    NOT NULL,
  code          TEXT    NOT NULL,
  -- sha256 of `code` and its UTF-8 length. Functions of a column that never
  -- changes, so they cannot drift; they exist so the ladder can name a program
  -- without reading its source (the same reason versus stores them).
  code_hash     TEXT    NOT NULL,
  size_bytes    INTEGER NOT NULL,
  language      TEXT    NOT NULL,
  submitted_at  TEXT    NOT NULL,

  -- Contest evaluation, against the pack's `seeds`. 'evaluating' until every
  -- seed has answered, or until the compile probe said the code does not
  -- build (X25).
  status        TEXT    NOT NULL,
  cases_done    INTEGER NOT NULL DEFAULT 0,
  cases_failed  INTEGER NOT NULL DEFAULT 0,
  -- The sum of the finished cases' scores, refreshed on every settle so an
  -- `evaluating` submission shows a partial sum (contract §二). int64, not
  -- int32: 150 cases x uint32::MAX overflows int32 (contract §九).
  score         INTEGER NOT NULL DEFAULT 0,

  -- System test, the pack's second seed batch. NULL until this turns out to
  -- be the last non-CE submission per player and the problem has ended (X23).
  -- Two independent state machines: `status='done'` with `st_status='running'`
  -- is a normal row -- the contest is scored and the re-run is in flight.
  st_status       TEXT,
  st_cases_done   INTEGER,
  st_cases_failed INTEGER,
  st_score        INTEGER,

  -- The compiler's own output when the probe failed, trimmed to 4 KiB
  -- (contract §五). Only ever shown to the author: a compiler echoes source
  -- lines, and the same X24 argument that hides per-case results hides this.
  compile_error   TEXT,

  CHECK (status IN ('evaluating','done','compile_failed')),
  CHECK (st_status IS NULL OR st_status IN ('pending','running','done'))
);

-- The ladder asks "this player's submissions, newest first" and the "current"
-- test asks "the last non-CE one of them"; the history endpoint asks the same
-- question without the CE filter. One index serves both.
CREATE INDEX IF NOT EXISTS engineering_submissions_by_user
  ON engineering_submissions(user_id, problem_id, track, id DESC);
-- System test start walks every player's last non-CE row on the problem.
CREATE INDEX IF NOT EXISTS engineering_submissions_by_problem
  ON engineering_submissions(problem_id, track, id DESC);

-- One row per finished case. **`phase` is in the key**, so contest case 47 and
-- system case 47 are two rows: they are different instances with different
-- inputs, and merging them would be wrong.
--
-- No `record_id` column, on purpose. A record is reclaimed and re-dispatched,
-- so the same case can be run twice; storing the record id would make "which
-- record ran this case" a question with a misleading answer. The record that
-- belongs to a case is in `engineering_jobs`, and the row there is the honest
-- record of *which dispatch* produced this result.
CREATE TABLE IF NOT EXISTS engineering_case_results (
  submission_id INTEGER NOT NULL
                REFERENCES engineering_submissions(id) ON DELETE CASCADE,
  phase         TEXT    NOT NULL,      -- 'contest' / 'system'
  case_index    INTEGER NOT NULL,      -- index into the pack's seed list
  verdict       TEXT    NOT NULL,      -- 'ok' / 'failed'
  score         INTEGER NOT NULL,      -- 0 when failed
  CHECK (phase IN ('contest','system')),
  CHECK (verdict IN ('ok','failed')),
  PRIMARY KEY (submission_id, phase, case_index)
);

-- The words the pack's judge earned, counted per submission and phase.
--
-- **`phase` is in the key, like `engineering_case_results`.** The contest seeds
-- and the system-test seeds are two different batches; one sum over both would
-- let a large contest run bury what happened in the re-run, and "how did this
-- program do after the contest" would stop being answerable.
--
-- **Engineering's own table, not versus's `submission_stats`.** That one's
-- foreign key points at versus's `submissions`; these ids are a separate space,
-- so a shared table would either refuse the insert or credit the words to a
-- match program that happens to own the same number. Table ownership is
-- docs/server-模块划分.md §六.
--
-- **No index on `tag`.** Every read is "this submission's words", which the
-- primary key serves; a problem-wide histogram would join through
-- `engineering_submissions` and reach these rows by `submission_id` too
-- (measured with EXPLAIN QUERY PLAN on 3200 rows: the planner picks
-- `engineering_submissions_by_problem` then this key, never a tag index).
-- Only a query with no submission and no problem in scope would want one, and
-- there is no such question -- the counts belong to a submission.
CREATE TABLE IF NOT EXISTS engineering_submission_stats (
  submission_id INTEGER NOT NULL
                REFERENCES engineering_submissions(id) ON DELETE CASCADE,
  phase         TEXT    NOT NULL,      -- 'contest' / 'system'
  tag           TEXT    NOT NULL,      -- the pack's own word, never the verdict
  count         INTEGER NOT NULL DEFAULT 0,
  CHECK (phase IN ('contest','system')),
  PRIMARY KEY (submission_id, phase, tag)
);

-- The final board, written once when the system test finishes.
--
-- **A table of its own, not a view over the live ladder** (contract §十一):
-- its rows come from a second evaluation whose case count differs, so its
-- `score` is a different quantity from `engineering_submissions.score`.
-- `rank` is computed at freeze time and stored, not recomputed per query -- a
-- published board must not move.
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

-- The problem's phase, in engineering's own table (X29).
--
-- **No row means "the contest is still on"** -- that is X29's consequence:
-- state is stored, never inferred. A row means `endsAt` has passed; `phase`
-- says how far the wind-down got.
--
-- `system_test_deadline_at` is written once at start (X46), not recomputed:
-- `endsAt + systemTest.timeoutMs` (default 6 h). Without it a platform whose
-- sandboxes are all gone would sit in `ending` for ever.
CREATE TABLE IF NOT EXISTS engineering_problem_state (
  problem_id              TEXT PRIMARY KEY REFERENCES problems(id),
  phase                   TEXT NOT NULL,   -- 'ending' / 'ended'
  system_test_started_at  TEXT,
  system_test_done_at     TEXT,
  system_test_deadline_at TEXT,
  CHECK (phase IN ('ending','ended'))
);

-- Which record runs which case, for which submission.
--
-- **This is the table X26 asks for instead of a `files LIKE` guess.** The spec
-- first proposed finding a submission's in-flight records by string-matching
-- the JSON in `records.files`; that is fragile and needs no schema change but
-- reads a column meant for data, not keys. A mapping table costs one insert
-- per record and answers three questions with one index each:
--
--   1. how many of this submission's records are in flight   (the N=4 limit)
--   2. has every seed answered                              (is it done)
--   3. which case does this record_id belong to             (settle)
--
-- It is also the only durable statement that "this evaluation was created for
-- submission X" -- `engineering_case_results` only exists once a case has
-- finished, and dispatch's `records` row does not know what a submission is.
CREATE TABLE IF NOT EXISTS engineering_jobs (
  submission_id INTEGER NOT NULL
                REFERENCES engineering_submissions(id) ON DELETE CASCADE,
  record_id     INTEGER NOT NULL UNIQUE REFERENCES records(id),
  case_index    INTEGER NOT NULL,
  phase         TEXT    NOT NULL,      -- 'contest' / 'system'
  PRIMARY KEY (submission_id, phase, case_index),
  CHECK (phase IN ('contest','system'))
);

-- `top_up` counts in-flight records per submission and phase. The UNIQUE on
-- record_id above already indexes settle's lookup.
CREATE INDEX IF NOT EXISTS engineering_jobs_in_flight ON engineering_jobs(submission_id, phase);
