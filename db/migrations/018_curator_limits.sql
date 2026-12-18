-- 018: curator limits the admin sets from Vesper/Mono, next to the storage budget.
-- * daily_titles: how many titles the curator may add for the whole household in 24 hours.
--   NULL: MUSE_CURATOR_DAILY_TITLES (unset there: no household limit, only the per-person cap).
-- * movie_gb / season_gb: the size the curator assumes for a film or a season until Radarr/Sonarr
--   report the real one. Matters with large quality profiles (a 4K remux is 40-80 GB).
-- Safe to re-run.

ALTER TABLE curator_setting ADD COLUMN IF NOT EXISTS daily_titles INTEGER CHECK (daily_titles IS NULL OR daily_titles >= 0);
ALTER TABLE curator_setting ADD COLUMN IF NOT EXISTS movie_gb INTEGER CHECK (movie_gb IS NULL OR movie_gb > 0);
ALTER TABLE curator_setting ADD COLUMN IF NOT EXISTS season_gb INTEGER CHECK (season_gb IS NULL OR season_gb > 0);
