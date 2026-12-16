-- dispatch: the evaluation primitive.
--
-- Applied after core/schema.sql (records.problem_id references problems.id)
-- and before versus/schema.sql (versus_records references records.id).
--
-- This file contains no column that only one problem type would understand.
-- `files`, `players` and `seed` are written by the problem type when it creates
-- a record and are handed back unchanged by /api/sandbox/work.

CREATE TABLE IF NOT EXISTS records (
  id             INTEGER PRIMARY KEY,
  problem_id     TEXT    NOT NULL REFERENCES problems(id),
  seed           TEXT    NOT NULL,

  -- What this evaluation runs. Written at create time by the problem type.
  files          TEXT    NOT NULL,           -- JSON: {filename: source code}
  players        INTEGER NOT NULL,           -- concurrent player limit (S58)

  -- Dispatch state machine.
  state          TEXT    NOT NULL,           -- created / dispatched / finished
  key            TEXT,                       -- the current dispatch's identity
  sandbox_token_hash TEXT,                  -- SHA-256 of the token; which machine has it
  dispatched_at  TEXT,
  deadline_at    TEXT,                       -- dispatched_at + wallMs + grace
  dispatches     INTEGER NOT NULL DEFAULT 0, -- how many times it was handed out

  created_at     TEXT    NOT NULL,
  finished_at    TEXT,

  CHECK (state IN ('created','dispatched','finished'))
);

-- A unique key is what makes `finish` idempotent: the second arrival of the
-- same key matches a row that is no longer 'dispatched'.
CREATE UNIQUE INDEX IF NOT EXISTS records_key ON records(key) WHERE key IS NOT NULL;

-- The dispatch query and the expiry sweep.
CREATE INDEX IF NOT EXISTS records_dispatchable ON records(state, created_at, id)
  WHERE state = 'created';
CREATE INDEX IF NOT EXISTS records_deadline ON records(deadline_at)
  WHERE state = 'dispatched';

-- A sandbox refused this evaluation recently; do not offer it to that machine
-- again until the cooldown passes (对接报告 §2.6). Lives here, not in core,
-- because it is about dispatch -- the refusal is an answer to /work.
CREATE TABLE IF NOT EXISTS refusals (
  sandbox_token_hash TEXT    NOT NULL,
  record_id     INTEGER NOT NULL REFERENCES records(id),
  refused_at    TEXT    NOT NULL,
  detail        TEXT,
  PRIMARY KEY (sandbox_token_hash, record_id, refused_at)
);

-- No index on refusals: the primary key is exactly the lookup column order
-- (sandbox_token_hash, record_id, refused_at), so a second index would be dead.