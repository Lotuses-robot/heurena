-- v7 -> v8: keep each submission's digest and byte size beside its source.
--
-- Both are pure functions of `code`, and `code` never changes after the row
-- is inserted -- a resubmission is a new row, and the only columns ever
-- updated are `is_active` and `frozen_at` (checked: no UPDATE in `src/`
-- touches `code`). So these two columns cannot disagree with the source they
-- describe; the risk that made them "computed on demand" does not exist.
--
-- ## Why store them at all
--
-- The games feed joined `submissions` for `sa.code, sb.code` only to hash it.
-- On a busy track that pulled ~131 KB of source per row into Python: 37 ms
-- of a 47 ms request, for a page of ten. A hash is 64 bytes and a size is an
-- integer, so the same page now reads what it needs and nothing more.
--
-- `size_bytes` is stored rather than derived from `LENGTH(code)`: `LENGTH` on
-- a TEXT value counts characters, not UTF-8 bytes, and a submission containing
-- non-ASCII characters would report a smaller size than the limit that
-- admitted it. The two must agree, so the byte count is what gets written.
--
-- ## The backfill
--
-- SQLite has no sha256 and `LENGTH` is the wrong measure, so rows already in
-- the table are filled in Python, once, at startup
-- (`lifecycle._backfill_submission_digests`). A row with a NULL hash has
-- never been read through the digest path, so filling it lazily would work
-- too -- the startup pass is what keeps the invariant simpler: after one
-- start, every row has both values.

ALTER TABLE submissions ADD COLUMN code_hash  TEXT;
ALTER TABLE submissions ADD COLUMN size_bytes INTEGER;

-- Finding the rows the startup pass has not filled yet. Partial, because a
-- finished database has no NULLs and the index would then only cost writes.
CREATE INDEX submissions_missing_digest
  ON submissions(id) WHERE code_hash IS NULL;