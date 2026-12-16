-- v13 -> v14: sandbox tokens are stored as SHA-256 hashes, never plaintext.
--
-- `records.sandbox_token` and `refusals.sandbox_token` held the bearer token
-- verbatim. Both columns are renamed to `sandbox_token_hash` and now hold the
-- same sha256 hex digest `sandboxes.token_hash` uses. A leaked database file
-- can no longer be replayed to authenticate as a sandbox.
--
-- ## Why existing values are cleared rather than hashed
--
-- SQLite has no sha256 function, and these two columns are runtime state:
--
--   * `records.sandbox_token_hash` names which machine holds a dispatch. A
--     server restart invalidates every in-flight dispatch anyway
--     (`records.invalidate_all_on_restart`), so a surviving value would be
--     stale by the time the upgraded server starts.
--   * `refusals` only enforces a 5-second cooldown (`REFUSAL_COOLDOWN_SECONDS`);
--     every pre-migration row has expired by the time the server is back up.
--
-- Clearing both keeps the migration honest: no row is left claiming a machine
-- it did not identify, and no plaintext snippet survives in the database file's
-- free pages beyond what VACUUM would reclaim.

ALTER TABLE records RENAME COLUMN sandbox_token TO sandbox_token_hash;
ALTER TABLE refusals RENAME COLUMN sandbox_token TO sandbox_token_hash;

UPDATE records SET sandbox_token_hash = NULL;
DELETE FROM refusals;
