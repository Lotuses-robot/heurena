-- v6 -> v7: statistics belong to a submission, not to a person (L64).
--
-- `player_tags` keyed on (user, problem, track, tag). That merged every
-- program a player had ever written into one record: a player who rewrote
-- their engine five times had five programs' results added together, and
-- nothing could say which one was strong.
--
-- The new table keys on `submission_id`. A submission is one program; rating
-- stays with the person (L1), and the two are now separate facts.
--
-- ## Wins are stored here too, as tags
--
-- `win` / `loss` / `draw` are the **platform's** outcome words -- every pack
-- produces them because `result` is a five-value contract. `black_win` and
-- the like are the **pack's** words. Both are counted the same way and both
-- are counted separately: `black_win` and `win` are different questions, not
-- one derived from the other.
--
-- ## The backfill is not in this file
--
-- Writing the counts needs each game's submission ids, which live in
-- `records.files` as JSON. SQL cannot read them into a column, so the two
-- steps below only make room. `tools/rebuild_stats.py` fills both.
--
-- Until that script runs, `submission_stats` is empty and the API reports
-- zeroes -- which is a valid state, not a broken one.

-- Which program each side ran. Written at settlement (or at creation, for
-- games that have not settled yet); indexed so "this submission's games" is
-- a lookup rather than a JSON scan.
ALTER TABLE versus_records ADD COLUMN submission_a INTEGER REFERENCES submissions(id);
ALTER TABLE versus_records ADD COLUMN submission_b INTEGER REFERENCES submissions(id);

CREATE INDEX versus_records_by_submission_a ON versus_records(submission_a);
CREATE INDEX versus_records_by_submission_b ON versus_records(submission_b);

-- One row per (program, word). Words come from two vocabularies -- see above.
CREATE TABLE submission_stats (
  submission_id INTEGER NOT NULL REFERENCES submissions(id),
  tag           TEXT    NOT NULL,
  count         INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (submission_id, tag)
);

-- The ladder reads "this player's totals", which is a join back through
-- `submissions`.
CREATE INDEX submission_stats_by_tag ON submission_stats(tag);

-- The frozen ladder shows the same two blocks the live one does, so it has to
-- remember the program that was current at the freeze. Copied, not joined:
-- play continues after a track ends (L14), and the final standings must keep
-- saying what they said.
ALTER TABLE rating_snapshots ADD COLUMN submission_id   INTEGER;
-- The program's digest at the freeze, so the final standings can show the
-- same `codeHash` the live ladder did (L64). Copied, not joined: the point of
-- a snapshot is that it does not follow later changes.
ALTER TABLE rating_snapshots ADD COLUMN code_hash       TEXT;
ALTER TABLE rating_snapshots ADD COLUMN cur_wins        INTEGER NOT NULL DEFAULT 0;
ALTER TABLE rating_snapshots ADD COLUMN cur_losses      INTEGER NOT NULL DEFAULT 0;
ALTER TABLE rating_snapshots ADD COLUMN cur_draws       INTEGER NOT NULL DEFAULT 0;

-- The old table merged programs; it cannot be split into the new shape
-- without the backfill, so it goes away rather than sitting there wrong.
DROP TABLE player_tags;