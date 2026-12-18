-- 019: every TMDB response Muse received, so a title is asked for once (muse_taste.tmdb.TMDBCache).
-- key: blind index of the request (which titles were looked up stays private); body: sealed.
-- Rows are kept for good; lists (trending, popular) are refreshed after MUSE_TMDB_LIST_CACHE_HOURS,
-- titles only when MUSE_TMDB_CACHE_DAYS is set. Safe to re-run.

CREATE TABLE IF NOT EXISTS tmdb_cache (
    key         TEXT PRIMARY KEY,
    body        JSONB NOT NULL,
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
