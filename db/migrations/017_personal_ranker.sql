-- Per-person ranker weights (muse_taste.learn.fit_personal): each person's weights are fitted on
-- their own impressions with the shared ranker as prior, so with little evidence they equal the
-- shared weights (docs/research/NEXT_GENERATION_ARCHITECTURE.md, stage 2). The weights describe
-- how this person chooses, so they are sealed like the taste profile. One row per user, replaced
-- on each fit. Safe to re-run.

CREATE TABLE IF NOT EXISTS ranker_model_user (
    user_id     UUID PRIMARY KEY,
    weights     JSONB NOT NULL,          -- sealed: {feature: weight}
    n_labels    INTEGER NOT NULL,
    n_positive  INTEGER NOT NULL,
    fitted_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
