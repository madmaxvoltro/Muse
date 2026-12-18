# Experiments

Every number here comes from `research/run_experiments.py` and `research/diagnose_loop.py`
running the **production** ranking code (`muse_taste.ranking`, `.rerank`, `.profile`) on a
synthetic world (`muse_taste.simulation`). Raw outputs are in `research/results/`. There is
no real user data; real-user validation is still required for everything below (see the end).

## Why a synthetic world

The repo's evaluator (`evaluate.py`) defines "relevant" as "went on to finish or rate it",
scored with the same signal model under test (MATHEMATICAL_AUDIT M6). It can't tell a
recommendation someone consumed from one they enjoyed, and it can't credit a discovery. The
simulator gives every person a true utility for every title:

`u(i,t) = θ_genre(t) + φ·z_i + 0.25·quality_i + ε_ui`, and `P(like) = σ(3(u − 0.5))`.

* `z_i` are latent attributes (cerebral, dark, fast) that cut across genres. They are visible in
  the embedding (linear R² = 0.90), as LLM tone descriptors are in Muse's documents.
* `ε_ui` is idiosyncratic: four local "pet niches" per person (smooth in embedding space) plus
  noise with sd 0.3.
* Behaviour is generated from utility with realistic distortions:
  * a popularity-weighted browse set of 40 titles, with softmax choice;
  * curiosity picks;
  * completion = σ(2.5u + completion_bias − 0.3);
  * ratings that are sparse and missing-not-at-random;
  * position-biased examination of rows (online).
* 9–26% of the catalog is liked, depending on the person, and P(like | completed) is 0.49–0.82.
* The world has 640 titles in 8 genres, d = 48.

**Person types (11)**: consistent, diverse (5 genres), changing (drift over the history),
sparse (14 titles), heavy (260), niche (one dark corner of one genre), contradictory (likes
genres, dislikes their cerebral titles, mild completion bias), obsession (a 45-day binge of a
genre that ends), overlapping (mild genre taste, strong cross-genre "cerebral" taste),
explorer (35% random picks), completionist (finishes almost everything).

**Protocol hygiene.**
* Test people use seeds 1–8 (offline, 88 people) and 1–4 (online, 44 people).
* Everything tuned used seeds ≥ 101: the Platt maps, the GP prior mean, the belief weights
  tried, and the auto-selection variant.
* Intervals are 95% percentile bootstrap over people (2000 resamples). Differences are paired
  against the reference strategy ("current" = the shipping pipeline with exploration off
  offline, and 12.5% exploration online).
* **Bold** = the interval excludes 0.

## 1. Offline: prediction (88 people)

| strategy | precision@10 | recall@10 | nDCG@10 | MAP@10 |
|---|---|---|---|---|
| random | 0.108 (**−0.480**) | 0.081 (**−0.554**) | 0.120 (**−0.554**) | 0.028 (**−0.453**) |
| popularity (Bayesian rating) | 0.085 (**−0.503**) | 0.051 (**−0.584**) | 0.090 (**−0.584**) | 0.016 (**−0.465**) |
| mean taste vector | 0.577 (−0.011 [−0.032, +0.010]) | 0.618 (−0.017 [−0.054, +0.018]) | 0.668 (−0.005 [−0.030, +0.018]) | 0.486 (+0.006) |
| **current** (ref) | **0.588** | **0.635** | **0.674** | 0.480 |
| current + belief feature (w = 0.5) | 0.582 (−0.006 [−0.019, +0.006]) | 0.632 (−0.003) | 0.668 (−0.005 [−0.018, +0.007]) | 0.485 (+0.005) |
| belief (GP) alone | 0.551 (**−0.037 [−0.061, −0.015]**) | 0.576 (**−0.059**) | 0.646 (−0.027 [−0.057, +0.001]) | 0.456 (−0.024) |
| belief, local kernel only | 0.571 (−0.017) | 0.613 (−0.022) | 0.664 (−0.010) | 0.476 (−0.004) |
| belief, linear kernel only | 0.535 (**−0.053**) | 0.546 (**−0.089**) | 0.630 (**−0.044**) | 0.432 (−0.048) |
| belief, homoscedastic | 0.546 (**−0.042**) | 0.571 (**−0.064**) | 0.637 (**−0.037**) | 0.448 (−0.033) |
| belief, no implicit calibration | 0.555 (**−0.032**) | 0.582 (**−0.053**) | 0.651 (−0.023) | 0.464 (−0.016) |
| belief, ML-II hyperparameters | 0.551 (**−0.037**) | 0.577 (**−0.058**) | 0.643 (**−0.031**) | 0.446 (−0.034) |

### By person type (nDCG@10)

| type | mean | current | +belief 0.5 | belief | belief no-cal | belief homosc. | belief linear-only |
|---|---|---|---|---|---|---|---|
| consistent | 0.624 | **0.635** | 0.631 | 0.624 | 0.621 | 0.625 | 0.626 |
| diverse | 0.594 | **0.655** | 0.600 | 0.586 | 0.591 | 0.582 | 0.541 |
| changing | **0.707** | 0.701 | 0.681 | 0.514 | 0.507 | 0.377 | 0.543 |
| sparse | 0.696 | **0.776** | 0.765 | 0.684 | 0.687 | 0.699 | 0.661 |
| heavy | 0.543 | **0.612** | 0.580 | 0.529 | 0.528 | 0.547 | 0.515 |
| niche | 0.785 | 0.767 | 0.788 | 0.782 | 0.786 | **0.806** | 0.720 |
| contradictory | 0.817 | 0.731 | 0.752 | 0.855 | **0.866** | 0.850 | 0.865 |
| obsession | **0.671** | 0.630 | 0.615 | 0.605 | 0.607 | 0.582 | 0.546 |
| overlapping | 0.687 | 0.652 | 0.715 | 0.757 | **0.783** | 0.749 | 0.767 |
| explorer | 0.600 | **0.633** | 0.593 | 0.590 | 0.584 | 0.563 | 0.555 |
| completionist | 0.624 | 0.618 | **0.628** | 0.581 | 0.599 | 0.625 | 0.591 |

(8 people per type; per-type differences have wide intervals and are indicative only.)

**Readings.**
1. The shipping pipeline is the best single ranker. Nothing tested beats it on average.
2. It is **not** more accurate than one mean vector. Its advantage is list quality (§3).
3. The GP belief model wins clearly when taste is an attribute across genres (overlapping
   +0.105, contradictory +0.124) and loses clearly when taste changes (−0.187) or is spread
   wide (diverse, heavy, explorer). Per-person model choice is needed. One global mix is wrong
   for somebody.
4. Decaying *precision* instead of preference is worth +0.137 nDCG on changing taste (belief vs.
   homoscedastic). This is the largest ablation effect.
5. Per-person calibration of "finished it" does not help ranking. It can't, since it's a
   constant shift (MATHEMATICAL_AUDIT M1).
6. Choosing GP hyperparameters by marginal likelihood is *worse* than fixed defaults. With
   positive-only, self-selected data the evidence is a poor guide, so ML-II is off by default.

### Per-person selection of the belief weight (tuning seeds only)

`belief.select_weight` uses temporal validation on a person's own last quarter of judged titles,
choosing among weights {0, 0.5, 1.5} by AUC.

| validation labels | ΔnDCG@10 vs current (33 tuning people) |
|---|---|
| consumption-based | +0.009 [−0.013, +0.036] |
| explicit ratings first | +0.004 [−0.021, +0.033] |

Neither variant is significant, and both mis-select for heavy and diverse people. With ~5 recent
explicit likes per person, the selection itself is too noisy to trust. **Not shipped.** It stays
available for the experiments, and the hierarchical model in the architecture doc is the
better route.

## 2. Offline: calibration

Probabilities vs. the true P(like) of every unseen title, using the expected Brier score and ECE
(10 bins). "Platt" = a logistic map from score to probability, fitted on 22 separate people.

| strategy | Brier (Platt) | ECE (Platt) | Brier (raw) | ECE (raw) | log loss (raw) |
|---|---|---|---|---|---|
| random | 0.090 | 0.037 | – | – | – |
| mean vector | 0.073 | 0.039 | – | – | – |
| **current** | **0.069** | **0.032** | – | – | – |
| current + belief 0.5 | 0.068 (**−0.001**) | 0.032 | 0.083 | 0.101 | 0.282 |
| belief | 0.071 | 0.038 | 0.083 | 0.101 | 0.282 |
| belief, ML-II | 0.074 | 0.047 | 0.116 | 0.172 | 0.372 |

Prior-mean sweep for the GP, on tuning seeds only (raw ECE): 0 → 0.201, −0.4 → 0.165,
−0.8 → 0.153, −1.2 → 0.131. −0.8 was chosen from a stated assumption (a ~15% base rate), not
by minimising ECE on this world.

**Reading.** Raw GP probabilities are miscalibrated by ~0.10. The cause is that positive-only,
self-selected evidence can't identify the base rate. A score passed through a fitted map is
better calibrated than the GP's own probability. Muse should not display "x% match" from either
until a map is fitted on real outcomes (impressions → `learn.py`).

## 3. Offline: discovery

| strategy | novelty@10 | serendipity@10 | intra-list diversity | catalog coverage |
|---|---|---|---|---|
| random | 0.464 | 0.025 | 1.061 | 0.705 |
| popularity | 0.495 | 0.019 | 1.069 | 0.066 |
| mean vector | 0.322 | 0.041 (**−0.018**) | 0.568 (**−0.168**) | 0.566 |
| **current** | 0.326 | **0.059** | 0.736 | 0.595 |
| current + belief 0.5 | 0.324 | 0.059 | 0.719 (**−0.017**) | 0.611 |
| belief | 0.323 | 0.064 | 0.691 (**−0.045**) | 0.620 |
| belief, linear only | 0.334 (**+0.008**) | 0.069 | 0.710 | **0.645** |

Serendipity is the share of the list that is truly liked *and* outside the person's two most
consumed genres (Ge et al. 2010).

**Reading.** The calibrated/MMR re-rank is what makes Muse's lists good. Compared with a mean
vector it raises diversity by 0.17 and serendipity by 0.018 at no accuracy cost.

## 4. Online: closed loop (44 people × 40 days)

Each day, Muse serves 10 titles. The person examines position j with probability
(1/(1+j))^0.7, takes the most appealing examined title if its utility is above 0, and with
probability 0.3 also picks something on their own. The outcome is fed back. At day 20, the
"changing" and "obsession" people drop their favourite genre and gain a new one.

| strategy | satisfaction | first 10 days | last 10 days | regret, first 10 | regret, last 10 |
|---|---|---|---|---|---|
| no explore | 0.366 (**+0.020**) | 0.527 (**+0.035**) | 0.246 | 0.289 (**−0.033**) | 0.461 |
| **current: explore 12.5%, kernel σ** (ref) | 0.346 | 0.492 | 0.248 | 0.323 | 0.462 |
| explore 25% | 0.325 (**−0.021**) | 0.458 (**−0.034**) | 0.243 | 0.359 (**+0.036**) | 0.469 |
| explore 12.5%, **belief σ** | 0.355 (**+0.008 [+0.003, +0.014]**) | 0.503 (**+0.011**) | 0.259 (+0.010 [−0.001, +0.024]) | 0.312 (**−0.011**) | 0.450 (−0.012) |

| strategy | accept rate | utility of accepted | liked discoveries | list turnover | recovery, 5 days after shift | recovery, days 31–40 |
|---|---|---|---|---|---|---|
| no explore | 0.928 | 0.553 | 0.02 | 0.329 (**−0.114**) | 0.074 | 0.155 (−0.050) |
| **current** | 0.931 | 0.553 | 0.00 | 0.443 | 0.076 | 0.204 |
| explore 25% | 0.916 | 0.563 | 0.00 | 0.533 (**+0.090**) | 0.095 | 0.246 (+0.041) |
| belief σ | 0.940 | 0.555 | 0.00 | 0.435 | 0.081 | 0.229 (**+0.025 [+0.002, +0.048]**) |

Satisfaction = mean true P(like) of the shown list. Regret = the oracle's top-10 P(like) minus
the list's. Satisfaction by person type is in `research/results/online.json`.

**Readings.**
1. **Belief-based uncertainty is a measured improvement over the current exploration**: it
   raises satisfaction, lowers regret and improves recovery after a change of taste. It is now
   the default (`ranking.UNCERTAINTY = "belief"`). Scores, and so exploit slots, are unchanged.
2. **Exploration costs list quality** in every configuration. Its benefit shows up after an
   abrupt change of taste (25% explore recovers best). In 40 days no strategy produced liked
   discoveries in unvisited genres. That is partly by construction, since these people's
   unvisited genres are disliked, so the simulation can't show long-horizon discovery value.
   The fixed 12.5% is unjustified either way. Make it adaptive (architecture doc, stage 4).
3. **All strategies get worse relative to the oracle over time** (regret 0.29 → 0.46).
   `diagnose_loop.py` tested the obvious hypothesis: taking mediocre recommendations pollutes
   the profile. It is **not supported**. Choosy people, who only accept titles with utility
   above 0.8, show the same rise (0.26 → 0.45; 22 people). The likelier explanation is
   *predictable-good depletion*: the system first uses up the good titles it can predict, and
   the remaining good titles are increasingly ones its model can't locate. That makes
   representational reach (M4) and genuine discovery more valuable as histories grow. This is
   a hypothesis, not a result.

## 5. Engineering measurements

| | before | after |
|---|---|---|
| pure-noise ranker refits adopted (40 seeds, 400 impressions) | 19/40 | 2/40 |
| late-committing event catalogued (integration test) | no | yes |
| `score_candidates`, 400 candidates × 400 anchors, d = 1024 | 14 ms (kernel σ) | 35 ms (belief σ) |
| `build_profile`, 600 titles, d = 1024 | 54 ms | 185 ms (stores belief state) |
| test suite against Postgres 16 | 141 passed, 1 failed | 161 passed (part 1), 169 passed (part 2) |

Timings ran on a 6-core CPU with other jobs running, so they are upper bounds.

## Part 2: the next stages, in a longer closed loop (88 people × 60 days)

`research/run_next_stages.py`, harness `muse_taste.lab.closed_loop`. Raw results:
`research/results/next_*.json`. Compact view: `research/summarise.py`.

**Loop.** Each day the strategy serves 10 titles. The person scans them with position bias
(η = 0.7), takes the most appealing one if any appeals, and watches organically 30% of days.
"changing" and "obsession" people switch favourite genre on day 30. Per-person rankers are
refitted every 7 days on the person's own logged impressions, labelled by
`learn.label_impression` and IPS-weighted exactly as `ranker_fit.py` does. "Good pick?" is
answered with probability 0.3, as loved / liked / disliked from true utility plus noise.

**Two worlds.** `trust_bias = 0`: whether someone finishes a title doesn't depend on who
suggested it. `trust_bias = 1`: people persist with what Muse suggested (+1 on the completion
logit), so consumption of recommended titles overstates liking. The real world is somewhere
in between, and which world holds is unknown.

**Protocol.** Every setting was chosen on tuning people (seeds 21–24, 44 people), across five
tuning rounds (`next_tune*.md`). The test used different people (seeds 1–8, 88 people).
Differences are paired per person with common random numbers; the 95% CI is a bootstrap
over people. "current" is the system as it stood after part 1 (belief σ, fixed 12.5%
Thompson exploration). "original" is the system before this work (kernel σ).

### What tuning found (and fixed) before the test

| finding | fix |
|---|---|
| provenance as a confidence discount alone has no effect (±0.001) | ranking scores use preference × decay, not confidence. Shrinking the implicit preference too (`RECOMMENDED_SHRINK_PREFERENCE`) gives the predicted pattern: neutral when finishing is unbiased, +0.013 to +0.015 when people over-finish suggestions |
| per-person ranker + "good pick?" cancel each other at prior strength 2 | answers turn picked-but-disliked titles into decisive negatives and a loose prior overreacts. At strength 32 the pair gives +0.014 / +0.009 |
| info-directed exploration took slots from the list tail, where calibration puts minority interests | slots are now reserved *before* the list is composed. Caught by `test_rerank_is_calibrated_and_explores` |
| info-directed "exploration" favoured near-duplicates of the dominant interest (5 of 6 slots in one fixture) | the information gain is discounted by similarity to what the list already holds. With a GP, judging a near-duplicate resolves little |
| the loop measured no list diversity | ILD and top-genre share added |

### Held-out test (88 people, 60 days)

Difference vs **current**, 95% CI; * = excludes 0.

| strategy | world | satisfaction | regret | last 20 days | ILD | top-genre share | explore hit rate |
|---|---|---|---|---|---|---|---|
| no exploration | 0 | +0.010 [+0.003, +0.018]* | −0.011* | −0.002 | −0.040* | +0.057* | – |
| | 1 | +0.013 [+0.006, +0.020]* | −0.016* | +0.007 | −0.039* | +0.048* | – |
| 2 fixed Thompson slots (control) | 0 | −0.008 [−0.013, −0.002]* | +0.010* | +0.009 | +0.037* | −0.045* | −0.004 |
| | 1 | −0.009 [−0.015, −0.003]* | +0.007 | +0.009 | +0.039* | −0.050* | −0.008* |
| info-directed exploration (stage 4) | 0 | +0.012 [+0.004, +0.019]* | −0.015* | −0.002 | −0.042* | +0.061* | +0.165* |
| | 1 | +0.013 [+0.006, +0.021]* | −0.022* | +0.007 | −0.040* | +0.054* | +0.157* |
| + "good pick?" + provenance (stages 3+4) | 0 | +0.017 [+0.009, +0.024]* | −0.025* | +0.006 | −0.013* | +0.019* | +0.166* |
| | 1 | **+0.028 [+0.021, +0.037]*** | −0.040* | +0.035* | −0.007 | +0.002 | +0.172* |
| + per-person ranker (all stages, shipped) | 0 | **+0.020 [+0.013, +0.028]*** | −0.034* | +0.010 | −0.011* | +0.010 | +0.169* |
| | 1 | **+0.027 [+0.020, +0.035]*** | −0.042* | +0.034* | −0.005 | −0.008 | +0.168* |

Against the **original** system (before part 1), the shipped stack scores satisfaction
**+0.025 [+0.017, +0.033]** and **+0.027 [+0.021, +0.035]**, regret −0.037 and −0.042, and ILD
−0.024 and −0.016. 67 and 72 of 88 people are better off (`next_test_final.json`). Every
person type gains on average in both worlds, from +0.005 (consistent, world 0) to +0.075
(sparse, world 0). The largest gains are for sparse (+0.05 to +0.08), obsession (+0.04 to
+0.05) and changing (+0.02 to +0.04) people.

Single stages from the first held-out run (`next_test.json`, threshold 0.03, before the
similarity discount), vs current:

| stage alone | satisfaction (world 0 / 1) | last 20 days (0 / 1) |
|---|---|---|
| per-person ranker (prior 32) | +0.005* / +0.004 | +0.016* / +0.013* |
| "good pick?" (30% answered) | +0.004 / +0.004 | +0.007 / −0.000 |
| provenance shrink 0.5 | +0.005 / +0.010* | +0.004 / +0.021* |

### Reading

1. **The stages are worth more together than apart**, and the combination is what ships. Each
   alone gives +0.004 to +0.013. Together they give +0.020 / +0.027, and the combination
   removes most of the narrowing exploration alone causes.
2. **How to explore matters more than how much.** Two fixed Thompson slots *lose*
   satisfaction. About two information-directed slots *gain* it, with an explore hit rate of
   0.32 vs 0.15. The threshold rarely binds at the shipped 0.3, so the gain comes from choosing
   the explored titles by expected regret per unit of information, not from adapting how often
   to explore. Adaptive *frequency* is not demonstrated.
3. **There is a diversity cost.** The shipped stack's lists are slightly less diverse than the
   original system's: ILD 0.86 → 0.84, and top-genre share +0.007 to +0.021. They're still far
   more diverse than no exploration or a mean vector. This is a real trade-off, reported, not
   tuned away.
4. **The per-person ranker's value on top of the others is not established**: −0.002 / +0.004
   vs stages 3+4, CIs straddle 0. It ships behind `MUSE_PERSONAL_RANKER` because it helps alone
   and doesn't hurt in combination.
5. **Recovery after a taste change** isn't significantly improved in the final test
   (+0.011 to +0.019, CIs include 0), though it was in some tuning rounds.
6. **Part 1's belief-σ effect is weaker here.** Current vs original is +0.004 [+0.000, +0.009]
   and +0.000 [−0.004, +0.004], against +0.008 in the 40-day loop. The explore hit rate gain
   (+0.05) is robust, but the satisfaction gain from σ alone is marginal.
7. **"No exploration" still beats exploration as it was** (+0.010 / +0.013). The shipped
   stack beats no exploration (+0.008 [−0.000, +0.016] and +0.011 [+0.004, +0.019]) while
   keeping list diversity.

## What this does not show

* **Nothing here is validated on real people.** The world embodies assumptions: utility is
  additive, attributes are linearly embedded, people are softmax choosers, and position bias
  follows a power law. A recommender designed around these assumptions would look good here.
  The GP had no such advantage: it lost on average.
* Rhythms, satiation, rediscovery, tags from real metadata, TMDB "related", household CF and
  mood aren't exercised (the world has no context, no collaborative graph and no text).
* The part-1 loop is 40 days and the part-2 loop 60 days. The 30% answer rate for "good pick?" is an
  assumption; real answer rates are unknown and the gains scale with them.
* The online loops are short. Long-term effects (taste formation, trust, fatigue across
  months) need the real system and explicit satisfaction feedback.

### What would validate on real data

1. Explicit-rating-only relevance in `evaluate.py`, as a separate column.
2. Explore-slot outcomes logged and compared with exploit slots, for acceptance, thumbs and
   later rewatch.
3. An A/B over the belief uncertainty, which is reversible: set `ranking.UNCERTAINTY = "kernel"`.
4. Periodic one-tap satisfaction questions on *consumed recommendations*, which the question
   queue can carry, as an independent satisfaction label.
