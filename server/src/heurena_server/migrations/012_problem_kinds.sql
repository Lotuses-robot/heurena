-- v11 -> v12: `problems.kind` learns `engineering`, and `estimated_duration_ms`
-- goes away.
--
-- Two changes to one table, done in one rebuild. SQLite cannot alter a CHECK
-- constraint in place, so adding a value means CREATE new / COPY / DROP old /
-- RENAME; dropping a column could be `ALTER TABLE DROP COLUMN` on 3.35+, but
-- running a second rebuild for a column nothing reads would mean copying the
-- table -- and taking the foreign keys off it -- twice (`X45`).
--
-- ## Why `estimated_duration_ms` is gone rather than kept and ignored
--
-- It was the third clock: declared in `meta.json`, never compared with the
-- other two, and no query ever read the column (X22). The evaluation's wall
-- clock is derived from `limits.wallMs` (`packs.evaluation_wall_ms`), so a
-- column here could only ever disagree with the number that runs the game.
--
-- ## The five tables that point at `problems`
--
--   records.problem_id, submissions.problem_id, ratings.problem_id,
--   matches.problem_id, rating_snapshots.problem_id
--
-- `migrations.run` turns `PRAGMA foreign_keys` off for the whole run and
-- checks `foreign_key_check` afterwards. That is what makes DROP TABLE safe
-- here: with enforcement on, SQLite would either refuse the drop or (worse)
-- cascade a delete through every child row. The child tables are the source
-- of truth for *their* rows; this migration only recreates the parent, and
-- every problem id is copied across unchanged, so no child can be orphaned.
--
-- Column order and defaults match `core/schema.sql` exactly. The upgraded
-- database and a freshly-created one must be indistinguishable -- that is
-- what `test_migrations.TestTheTwoPathsAgree` asserts for every version.

CREATE TABLE problems_v12 (
  id              TEXT PRIMARY KEY,
  title           TEXT NOT NULL,
  kind            TEXT NOT NULL,
  statement_path  TEXT NOT NULL,
  judge_path      TEXT NOT NULL,
  starts_at       TEXT NOT NULL,
  ends_at         TEXT NOT NULL,
  total_memory_mb INTEGER NOT NULL,
  -- Carried over verbatim. The default is the same literal
  -- `002_tracks.sql` gave every pre-tracks row; keeping it here means a row
  -- inserted by hand between migrations still gets a valid track list.
  tracks          TEXT NOT NULL DEFAULT
                    '[{"id":"main","name":"默认"}]',
  fingerprint     TEXT NOT NULL,
  loaded_at       TEXT NOT NULL,
  CHECK (kind IN ('versus','engineering'))
);

INSERT INTO problems_v12
    (id, title, kind, statement_path, judge_path, starts_at, ends_at,
     total_memory_mb, tracks, fingerprint, loaded_at)
  SELECT id, title, kind, statement_path, judge_path, starts_at, ends_at,
         total_memory_mb, tracks, fingerprint, loaded_at
    FROM problems;

DROP TABLE problems;

ALTER TABLE problems_v12 RENAME TO problems;
