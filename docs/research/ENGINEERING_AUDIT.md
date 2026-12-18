# Engineering audit

Scope: the taste-engine path end to end (adapters → ingestion API → event store → worker
catalog/profile build → recommendation API request path → impressions → ranker re-fit), plus
a lighter pass over the multi-space engine. Line references are to `HEAD` at the start of the
audit (commit `00f6a05`) unless marked *now*.

## How the data actually flows

```
adapter ──POST /events (per-adapter key, source forced by key)──▶ ingestion-api
  _insert(): incognito filter → encrypt (blind ids, sealed metadata) → INSERT / INSERT … WHERE NOT EXISTS (dedupe_key)
                                     │  event.ingested_at DEFAULT now()  (= transaction start)
embedding-worker cycle (worker.py) ──┤
  catalog.sync_items(since=watermark) → item upserts → rebuild_canon → TMDB/LLM enrich → embed → Qdrant
  profiles.recompute_users(touched ∪ everyone-if-daily)
     events → signals.aggregate → profile.build_profile → related/household/evolution/LLM labels
     → taste_profile (sealed JSON, computed_at)
  ranker_fit.fit (daily) → ranker_model (global weights)
recommendation-api /recommendations
  profile + apply_recent(events with ingested_at > computed_at)
  → generators (Qdrant ANN per interest, item2item, related, household, backlog, mood, quality, stretch)
  → union of candidates (RRF score computed, see E6) → score_candidates → rerank.select → impressions
```

The implementation matches `docs/recommender.md` closely, with the discrepancies listed under
E6 and in the maths audit (M7). The codebase is unusually careful: encryption at rest with blind
indexes, least-privilege DB roles, write-only adapters, pure functions for all scoring, and an
offline evaluator. Most findings below are race windows and statistical hygiene, not design
errors.

## Findings

Severity: **High** = silent loss or corruption of user data or recommendations; **Medium** =
wrong behaviour in a realistic situation; **Low** = edge case or hygiene.

### E1. Catalog watermark skips late-committing events, permanently. **Medium-High** (fixed)

`services/embedding-worker/catalog.py:64-66`: the worker advances its watermark to
`max(ingested_at)` of committed rows. `ingested_at` defaults to `now()`, which in Postgres is
the **start of the inserting transaction**. Imports insert in 2000-row transactions
(`ingestion-api/app/main.py:363`). If a batch starts at T₀, a single adapter event commits at
T₁ > T₀ and the worker runs between the two commits, the watermark becomes T₁ and the batch
(ingested_at = T₀ < T₁) is never read by `sync_items`. Its items are never catalogued, so they
get no canonical key and no vector, and those events are silently ignored for taste. Nothing
re-scans: the daily full profile refresh reads events but not the item catalog. Onboarding
imports, the moment Muse most needs history, are exactly the long transactions that trigger it.

*Reproduction*: `tests/integration/test_worker.py::test_watermark_waits_for_late_commits`
inserts a row, syncs, then inserts a row whose `ingested_at` is 20 s older than the first
(as a late commit has). The old code catalogues 1 of 2 items; the fix catalogues both.

*Fix (now)*: the watermark only advances to `now() − MUSE_INGEST_WATERMARK_LAG_S` (default
120 s); newer rows wait one cycle. A transaction open for longer than the lag can still be
missed. A complete fix needs a commit-ordered sequence, such as a `bigserial` assigned by a
trigger at commit, or logical decoding. That is noted under *Remaining*.

### E2. Profile `computed_at` hides events that arrive during the cycle. **Medium** (fixed)

`services/embedding-worker/profiles.py:138` reads every user's events at the start of
`recompute_users`, but `:215` stamps `computed_at = now()` at **write** time, which can be
minutes later: household signals for everyone are computed first, then LLM labels and
narratives per profile. The API folds in only events with `ingested_at > computed_at`
(`engine.py:55`), so an event ingested in between is in neither the profile nor the recent
fold until the next cycle, up to `MUSE_FULL_PROFILE_HOURS` later for untouched users. A
thumbs-down in that window doesn't repel, and the title can be recommended again.

*Fix (now)*: `computed_at` is a snapshot taken *before* the read, minus the same ingest lag. The
overlap window is handled by E4's idempotent fold.

### E3. Dedupe insert is not race-safe. **Low** (documented, not fixed)

`shared/muse_schema/storage.py:24-33` uses `INSERT … WHERE NOT EXISTS (… dedupe_key …)`
under READ COMMITTED, and the index on `dedupe_key` (`005_event_dedupe.sql`) is not unique.
Two concurrent requests carrying the same key can both insert, for example an adapter retry
after a client timeout, or the same import uploaded twice in parallel. Impact is small because
`signals.py` reduces events per title (completions are counted per day), but track plays are
counted and can be inflated. *Proposed fix*: a unique partial index on
`(user_id, source, (metadata->>'dedupe_key'))` with `ON CONFLICT DO NOTHING`. That needs a
migration that first removes existing duplicates, so it is left for a deliberate change.

### E4. Request-time folding keeps contradicted judgements and duplicates. **Medium** (fixed)

`engine.py:153-187` (`apply_recent`):
* a new thumbs-down on a title that is a positive anchor adds a negative prototype but leaves
  the positive anchor, so the title both attracts (`item_sim`) and repels (`negative`) its
  neighbours; a new love for a disliked title leaves its repulsor in place;
* titles already in the profile are re-added, which matters once E2 makes the windows overlap;
* `aggregate(recent, disabled_sources=…)` ignores `source_weights`, so the slider worked in
  the worker but not in the request-time fold.

*Fix (now)*: the pure `fold_recent()` removes the contradicted entry, skips titles already
present and passes `source_weights`. Tests: `tests/test_audit_fixes.py`.

### E5. Watchlisted titles accumulate fatigue. **Low** (design note)

`engine.py:301-312` counts distinct days a title was shown in 30 days (non-explore). A
watchlisted, unwatched title shown on five days gets `fatigue ≈ 0.81 × −0.50 = −0.41`, which
outweighs its `intent` contribution (`0.45 × 0.82 = 0.37`). That is defensible ("you keep not
picking it") but it contradicts the explicit want-to-watch. It's flagged for a product decision
and not changed.

### E6. RRF fusion is computed but has no effect on ranking. **Low** (doc discrepancy)

`engine.py:339` computes `rrf(lists)`. The fused score is stored on `CandidateInput.rrf`
(`:367`), and `score_candidates` never reads it. The pool is simply the *union* of all
generators. Only the generator **count** survives, as the `consensus` feature. The docs
("fused with Reciprocal Rank Fusion") describe something the code doesn't do. This isn't a bug:
the ranker re-scores every candidate, so fusion is only relevant to pool truncation, and the
pool isn't truncated. But the generator weights in `retrieval.GENERATOR_WEIGHT` are dead
configuration.

### E7. The ranker re-fit adopts noise. **Medium** (fixed)

`shared/muse_taste/learn.py:160`: learned weights are adopted when held-out AUC beats the
hand-set weights by 0.01. The AUC on a few hundred impressions has a standard error of several
hundredths (Hanley & McNeil 1982). Measured on pure-noise data (400 impressions, features
unrelated to the label, 40 seeds), the old rule **adopted 19/40 fits (48%)**. Weights are
global across all users, so one lucky noise fit changes everyone's ranking.

*Fix (now)*: also require the 5th percentile of a paired bootstrap of the AUC gain (same
held-out rows, 200 resamples) to be above 0. Noise adoption drops to **2/40 (5%)**, the nominal
rate, and the existing "learns real signal" test still passes. Tests:
`tests/test_audit_fixes.py::test_ranker_refit_*`.

### E8. One ranker for everyone. **Medium** (addressed in part 2: per-person ranker, migration 017)

`engine.py:96` loads the single newest adopted `ranker_model` row, and `ranker_fit.py` pools
every user's impressions. Feature meaning varies by person. The experiments
(`EXPERIMENTS.md`) show the best feature mix differs strongly between person types: belief
features gain +0.10 nDCG for attribute-driven tastes and lose −0.19 for fast-changing ones. A
hierarchical model (global prior, per-user deviation) is the principled answer. See
`NEXT_GENERATION_ARCHITECTURE.md`, stage 3.

### E9. Validation leakage in the audio preference model. **Low**

`services/embedding-worker/taste_models.py:271` validates on a random permutation. The repo's
own evaluator insists on temporal splits (Ji et al., TOIS 2023) for exactly this reason. The
held-out AUC that gates `describe()` is optimistic.

### E10. Test hardcodes the CI port. **Low** (fixed)

`tests/integration/test_admin_security.py:57` builds role DSNs with `127.0.0.1:5433`, so the
test fails against any other database. It now reads the host and port from
`MUSE_TEST_DATABASE_URL`.

### Other observations (no change needed)

* **Idempotency**: imports carry dedupe keys. Answers use `answer:{qid}:{canon}:{action}`. Good.
* **Security/privacy**: blind indexes, sealed metadata, per-role grants and the write-only
  adapter keys are consistent along the whole path. The belief state added to profiles is
  sealed with the profile. It contains the catalog-mean vector (not personal) and calibrated
  values keyed by blind canonical keys.
* **Complexity**: the request path is O(candidates × anchors). Ward clustering in the worker is
  O(n²) memory for n ≤ 1500. The belief adds an O(n³) Cholesky for n ≤ 400 anchors (~5 ms).
  It is only built when enabled (see below).
* **Observability**: worker heartbeats are counts only, with no personal data. Ranker fits log
  AUCs. There is no metric that tracks *outcomes* of explore slots separately. That would be the
  first online signal of whether exploration teaches anything, and it is recommended.

## Test status

| | before | after |
|---|---|---|
| full suite against Postgres 16 | 141 passed, 1 failed (E10), 3 skipped | 169 passed, 3 skipped |
| new tests | | `test_belief.py` (11), `test_audit_fixes.py` (4), `test_research_lab.py` (3), `test_next_stages.py` (6), information-directed rerank (1), watermark + sealed personal-ranker integration tests (2) |

## Remaining

* E1 needs a commit-ordered sequence for a complete fix.
* E3 needs a deduplicating migration.
* E5 needs a product decision.
