-- v4 -> v5: `reason` becomes a queryable column (L60).
--
-- The outcome contract now requires a `reason` string, and the statistics
-- endpoint counts it. Counting meant `json_extract(outcome, '$.reason')` on
-- every row: measured at 37 ms for 2148 rows and linear beyond that, because
-- no index can cover an expression evaluated per row.
--
-- A VIRTUAL generated column costs no storage and no write time; the index
-- on it turns the histogram into an index scan. `verdict` was already done
-- this way, so this is the same shape applied to the second field the
-- platform counts.
--
-- NULL for outcomes written before this migration that have no `reason`.
-- Nothing is backfilled: a judge that did not record why chose not to, and
-- inventing a reason would put a number on the histogram that no game
-- produced.
ALTER TABLE versus_records ADD COLUMN reason TEXT
  GENERATED ALWAYS AS (json_extract(outcome, '$.reason')) VIRTUAL;

CREATE INDEX versus_records_reason ON versus_records(reason);
