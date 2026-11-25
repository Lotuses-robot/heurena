-- v10 -> v11: `model.bin`, the optional weights a submission may carry.
--
-- A model is up to 64 MiB of arbitrary bytes, so it cannot live on the
-- submission row the way the code does: `code` is read on every dispatch and a
-- blob that size would make every `SELECT code` a 64 MiB read. It gets its own
-- table, its own id, and a content hash.
--
-- ## Why both `id` and `hash`
--
--   id    the foreign key target. Stable, narrow, never changes.
--   hash  sha256 of the content. The player can compare it; after the content
--         is collected the row can still say "it was this file".
--
-- They name the same thing for two different jobs; neither derives the other.
--
-- ## Quota lives on the submission, not the model
--
-- The user's rule is "quota is charged per submission and never refunded", so
-- uploading the same bytes twice must cost twice. A `SUM(size_bytes)` over
-- `models` would deduplicate; `model_bytes` on the submission row cannot,
-- because each upload writes its own row.
--
--   uploaded a model      model_bytes = len(model)   charged
--   reused the last one   model_bytes = 0            not charged
--   a row from before v11 model_bytes = 0            never charged
--
-- ## Rows are never deleted
--
-- Collection sets `content = NULL` and leaves `id`, `hash` and `size_bytes`.
-- `submissions.model_id` stays valid, the interface can say "model collected,
-- was 16.8 MB, hash abc…", and the quota arithmetic (which is on the
-- submission) is unaffected. Deleting rows would break the foreign key and
-- make the quota depend on what is still on disk -- two facts that should not
-- be able to disagree.

CREATE TABLE models (
  id         INTEGER PRIMARY KEY,
  hash       TEXT    NOT NULL UNIQUE,
  content    BLOB,
  size_bytes INTEGER NOT NULL,
  created_at TEXT    NOT NULL
);

-- The GC walk looks for models whose content is still present.
CREATE INDEX models_with_content ON models(id) WHERE content IS NOT NULL;

ALTER TABLE submissions ADD COLUMN model_id INTEGER REFERENCES models(id);

-- Charged quota for **this** submission. `NOT NULL DEFAULT 0` so every row
-- written before models existed counts as "paid nothing", which is true.
ALTER TABLE submissions ADD COLUMN model_bytes INTEGER NOT NULL DEFAULT 0;

-- The quota query is `SELECT COALESCE(SUM(model_bytes),0) FROM submissions
-- WHERE user_id=? AND problem_id=? AND track=?` -- **per track**, because the
-- AI and human tracks are separate contests and charging one against the
-- other would make entering both cost twice for the same work.
--
-- `track` is the third column so the whole predicate is one index range; a
-- `(user_id, problem_id)` index would still narrow to the player's rows and
-- then filter, which is fine at the measured size (the heaviest real pair is
-- 31 rows) but there is no reason to leave the column out.
CREATE INDEX submissions_model_bytes
  ON submissions(user_id, problem_id, track);