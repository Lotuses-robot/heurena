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
  -- JSON array of {"id","name","rule"?}. Written once from the pack, like
  -- ends_at: deleting a track that has matches would orphan them, so the
  -- loader refuses a change rather than applying it (L48).
  tracks                TEXT NOT NULL DEFAULT
                          '[{"id":"main","name":"默认"}]',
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
