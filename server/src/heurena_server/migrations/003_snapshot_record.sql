-- v2 -> v3: the snapshot keeps the player's record, not just the rating.
--
-- The frozen ladder is the final standings. It used to carry rank, rating and
-- a games-played count; the count alone answers "how much did they play" but
-- not "how did they do", which is the first thing anyone reads a ladder for.
--
-- These are copied at the freeze, never recomputed: play continues after a
-- track ends (L14), so a count taken now would differ from the one the live
-- ladder showed at the end -- which is the bug the whole snapshot exists to
-- avoid.
--
-- `games_played` is deliberately **not** stored: it is wins + losses + draws.
-- A snapshot written by any earlier version has no such column, so nothing is
-- lost by not adding one.
--
-- These columns are new, so existing rows take the defaults. A snapshot frozen
-- before this migration reports zeros and a NULL `last_game_at`: the numbers
-- at that moment were never recorded, and inventing them now would be worse
-- than an honest zero.
ALTER TABLE rating_snapshots ADD COLUMN wins           INTEGER NOT NULL DEFAULT 0;
ALTER TABLE rating_snapshots ADD COLUMN losses         INTEGER NOT NULL DEFAULT 0;
ALTER TABLE rating_snapshots ADD COLUMN draws          INTEGER NOT NULL DEFAULT 0;
ALTER TABLE rating_snapshots ADD COLUMN forfeits       INTEGER NOT NULL DEFAULT 0;
ALTER TABLE rating_snapshots ADD COLUMN matches_played INTEGER NOT NULL DEFAULT 0;
ALTER TABLE rating_snapshots ADD COLUMN last_game_at   TEXT;