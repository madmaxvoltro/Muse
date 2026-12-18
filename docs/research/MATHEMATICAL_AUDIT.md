# Mathematical and statistical audit

Each model in the taste engine is examined against ten questions: what it estimates, its
assumptions, whether those hold, what it discards, its biases, its behaviour with sparse data,
with correlated data and under change, whether it is calibrated, and whether it can be
measured. The verdicts lean on the experiments in [`EXPERIMENTS.md`](EXPERIMENTS.md). Those run
on a synthetic world where true preference is known, because the repo's own evaluator cannot
separate consumption from enjoyment (M6).

Summary of verdicts:

| | component | verdict |
|---|---|---|
| M1 | per-title signals (`signals.py`) | sound reduction; **conflates consumption with preference**, measurably |
| M2 | time decay | **decays the wrong quantity** (preference instead of certainty) |
| M3 | uncertainty / confidence (`ranking.py`) | **not a probability; 0.5 at zero evidence; counts correlated evidence as independent**. Replaced |
| M4 | multi-interest clusters (`profile.py`) | buys diversity, **not accuracy**; blind to cross-genre attributes |
| M5 | tag affinities | double counts correlated tags; no baseline subtraction |
| M6 | offline evaluator (`evaluate.py`) | ground truth = consumption; cannot test the claims made with it |
| M7 | RRF, generator weights | computed, unused |
| M8 | learned ranker (`learn.py`) | sound MAP formulation; **adoption rule accepted noise**. Fixed |
| M9 | exploration (`rerank.py`) | Thompson over a heuristic sigma; **costs satisfaction without measurable payback** in 40 days |
| M10 | calibration and diversity re-rank | sound (Steck 2018, MMR); arbitrary λ's, not validated |

---

## M1. From events to one judgement per title

**Estimates.** A signed preference and a confidence ("evidence mass") per title, after Hu,
Koren & Volinsky (2008).

**Assumptions.** Each action pattern has a fixed meaning shared by everyone. Completing a film
is 1.0, the same as an explicit thumbs-up (`RATING_PREF[1] = 1.0`, `signals.py:40, :302`).

**Valid?** No, and it matters. In the synthetic world, P(like | completed) ranges from 0.49
(people whose taste is changing) to 0.82 (sparse users) across person types. People finish
things they don't love: sunk cost, background viewing, completionism. Mapping every
completion to a "thumbs-up" equivalent makes the positive set noisy in a person-dependent way.

**Discards.** *How* something was finished. Rewatch is kept (log₂ n), but the rest goes: speed
(binged in a day vs. over weeks), pauses, the time of the next session. Explicit ratings also
erase the implicit evidence for the same title. This audit added `completed` and `rated` flags
so the two can be compared.

**Bias.** Selection: almost every observation is positive, because people choose what they
expect to like. Missing ratings are not random either: strong feelings are rated more often
(Marlin & Zemel 2009). Any model fitted to these values learns "regions I visited", not
"regions I like" (M3).

**Sparse, correlated, changing.** The per-title reduction is the repo's best decision. It
removes adapter chattiness (the legacy pipeline scored recall 0.00 on the old synthetic test)
and handles 1000 repeat plays correctly: a single explicit negative overrides them
(`tests/test_belief.py::test_explicit_negative_beats_many_listens`).

**Tested remedy that failed.** Per-person "meaning of completion" (`belief.calibrate_implicit`):
the shrunk mean of explicit preference over titles that were both finished and rated replaces
the constant 1.0. It made no measurable difference to ranking (belief vs. belief-nocalibration
nDCG@10 0.646 vs 0.651, n.s.). The reason is structural. A per-person constant shifts **every**
finished title equally, so it can't reorder them; it only moves them relative to the prior and
to rated titles. The information that separates a loved finish from a dutiful one has to come
from *per-title* evidence: rewatch, time to finish, explicit rating, what was watched next, and
questions (the abandon/questions queue already does this for abandons). Kept for calibration,
not ranking.

## M2. Time decay

`ItemSignal.weight = preference × 0.5^(age/half-life)` (`signals.py:85`). Then `weight` is
used for interest importance, anchors and tag affinities.

**What's wrong.** It shrinks the preference toward zero, so a two-year-old "loved it"
(2.0 × max(0.5^(730/540), 0.35) = 0.78) weighs less than last week's dutiful completion (1.0).
Mathematically, old evidence about a *possibly drifted* preference should lose **precision**,
not **magnitude**. In a dynamic linear model the state's variance grows between observations
(West & Harrison 1997). With discount factors or power priors the likelihood of old data is
raised to a power < 1 (Ibrahim & Chen 2000). Either way, the sign and expected value of old
evidence are unchanged; it just counts less against newer evidence.

For **importance** (how much a person is into an interest *now*), decaying magnitude is the
right quantity, and the existing code is correct there.

**Evidence.** In the belief model, decaying precision instead of magnitude is the difference
between nDCG@10 0.514 and 0.377 for people with changing taste (belief vs.
belief-homoscedastic, `EXPERIMENTS.md` per-archetype table). That is the largest single
ablation effect measured.

**Global half-lives.** The 120-day and 540-day values are not fitted. A per-person half-life
could be estimated from how fast their interest shares move (the evolution timeline already
measures drift). This is left to future work because it needs a validation target the
synthetic world would have to be designed around.

## M3. Uncertainty and "confidence"

`ranking.py:185-249` (HEAD):
`n_eff = Σ_a kern(a)·log1p(conf_a)` with `kern = clip(normsim)^3`;
`σ = 0.5/√(1+n_eff) · (1+disagreement)`; `confidence = 1 − σ/(2·0.5)`.

1. **Zero evidence reports confidence 0.5**: σ = 0.5, so conf = 1 − 0.5 = 0.5. The
   "Muse isn't sure" label (confidence < 0.3) fires on *disagreement*, almost never on
   *ignorance*.
2. **Correlated evidence counts as independent.** Ten near-duplicate anchors (a franchise, one
   director's filmography) add ten kernel contributions. Under any model where they share one
   latent value, they're ten noisy looks at one point.
3. **Every observation is equally reliable**, apart from `log1p(conf)`. A finished film and an
   explicit rating differ by a factor of ~1.3.
4. **Not a probability**, and not calibrated to anything.

**Replacement** (`shared/muse_taste/belief.py`). A Gaussian process over the embedding sphere
with heteroscedastic noise σᵢ² = c/(confidenceᵢ·decayᵢ) and kernel
`s_lin²⟨x−μ, x′−μ⟩ + s_loc²·exp(−(1−cos)/ℓ²)`:

* no evidence → posterior = prior → confidence 0 (tested);
* duplicates: ten copies at noise σ² are *exactly* one observation at σ²/10 (tested). Distinct
  titles near a candidate inform more than copies of one (tested);
* reliability and age enter as precision (tested);
* output: posterior mean, std, P(f > τ) and an effective number of observations.

**Calibration.** Raw GP probabilities are *not* well calibrated: ECE 0.10 vs. 0.03 for the
current score after Platt scaling on held-out people. The cause is selection bias, not a
defect of the GP. All evidence is positive and self-chosen, so the data can't identify the
prior mean (what an untouched title is worth). It is a population quantity. A prior mean of
−0.8 (an assumed ~15% base rate) cut ECE from 0.20 to 0.15 on calibration people (0.10 on the test people). Beyond that,
a monotone map fitted on outcomes is needed. In production that is the re-fitted ranker's
logistic link (`learn.py`), which sees impression outcomes. Muse should not show GP
probabilities to people as "x% match" until that map exists.

**Effect on ranking.** As a ranking feature the GP mean does not help on average (nDCG −0.005,
n.s., at weight 0.5; −0.027 alone). It ships with weight 0. **As the source of uncertainty for
exploration it helps** in the closed loop: satisfaction +0.008 [+0.003, +0.014], regret
−0.011, recovery after a taste change +0.025 [+0.002, +0.048]. It is now the default
(`ranking.UNCERTAINTY = "belief"`). Scores, and therefore exploit slots, are unchanged.

## M4. Taste representation: interest clusters

Ward agglomerative clustering with an adaptive cut at `COHERENCE_TARGET = 0.42`
(`profile.py:47, :183`). Medoids are used for retrieval and centroids for scoring
(PinnerSage).

**Estimates.** A partition of liked titles into coherent regions, plus their weights.

**Assumptions.** Taste is a union of separable regions of embedding space; Euclidean Ward
on unit vectors approximates spherical structure (‖x−y‖² = 2−2cos, so this is fine).

**Valid?** Partly. The synthetic world contains both kinds of structure: genre regions, and
attribute *directions* that cut across genres (z·φ, e.g. "cerebral").

| person type | mean vector | current (clusters + features) | GP, linear part only |
|---|---|---|---|
| diverse (5 genres) | 0.594 | **0.655** | 0.541 |
| overlapping (likes "cerebral" in every genre) | 0.687 | 0.652 | **0.767** |
| contradictory (likes genres, dislikes "cerebral" within them) | 0.817 | 0.731 | **0.865** |

nDCG@10, 8 people per type (`EXPERIMENTS.md`). Clusters win when taste really is a union of
regions. A *direction* model wins by 0.10–0.13 when taste is an attribute across regions,
which is the brief's "intellectual complexity" case. Clusters can't represent "the same reason
in three genres", nor "this genre, but not its cerebral corner".

**Accuracy vs. diversity.** Across all 88 people the single mean vector is statistically tied
with the full multi-interest pipeline on accuracy (nDCG@10 −0.005 [−0.030, +0.018]). It is far
less diverse (ILD 0.57 vs 0.74) and less serendipitous (0.041 vs 0.059). The repo's
documentation credits multi-interest profiles with large recall gains. Those gains come from a
synthetic test built with a "decoy" genre placed exactly between two loves, which is the one
case where averaging must fail. That is a real failure mode, but it isn't the typical one. The
case for clusters is list quality, not accuracy, and the docs should say so.

**Alternatives considered.**
* *Spherical k-means / von Mises–Fisher mixtures* (Banerjee et al. 2005): a proper generative
  model on the sphere, with model selection by BIC instead of a coherence threshold. Same
  representational limits as Ward.
* *Density-based (HDBSCAN)*: handles noise points (the one-off curiosity watch), but
  is unstable at household data sizes.
* *Hierarchical* (keep the dendrogram): would let "crime" contain "Nordic crime" and
  "heist". It's cheap, since Ward already builds the tree, and is useful for explanation.
* *Latent factors / directions*: the GP's linear kernel is Bayesian linear regression on the
  centred embedding, so it learns preference *directions*. That is the component that captures
  cross-genre reasons. The proposal (`NEXT_GENERATION_ARCHITECTURE.md`) is a hybrid: clusters
  for retrieval and list composition, directions for scoring, with the mix chosen per person
  by a hierarchical model rather than globally (the per-type table shows no single mix wins).

## M5. Tag affinities

`val = Σw/(c+1) · log1p(c) · idf · ns_weight` (`profile.py:380`).

* `Σw/(c+1)` is a shrunk mean toward 0, and `log1p(c)` then rewards support. Together they
  grow roughly like `log c` for a consistently liked tag: shrinkage and a count bonus applied
  twice.
* **No baseline subtraction.** Because nearly all observations are positive (M1), almost every
  frequent tag is "liked". The informative quantity is preference *relative to the person's
  average*. Without it, a ubiquitous tag ("drama") scores high on frequency alone, and IDF only
  partly corrects that.
* **Correlated tags are independent evidence.** One liked film contributes its director, writer,
  three cast members and collection, each as a separate "affinity" that sums in `tag_raw`
  (`ranking.py:213-220`). Dividing by √(#tags) helps, but co-occurring tags still multiply one
  observation.

Proposed (not implemented; needs its own ablation): center on the person's mean preference, and
fit tag effects jointly (ridge on the tag-indicator matrix, which spreads one film's credit over
its correlated tags) instead of per tag.

## M6. The offline evaluator cannot test what it is used to claim

`evaluate.py:95`: relevant = titles first touched after the cut whose *final aggregated
preference* exceeds 0.5. So "relevant" means "went on to finish or rate it", as judged by the
same `signals.py` under evaluation. Three consequences:

1. Changes to `signals.py` move the ground truth along with the prediction.
2. Recommending what someone *would* love but never found scores 0. Discovery is invisible by
   construction.
3. On real data, only explicit ratings are an independent satisfaction signal.

`muse_taste.simulation` and `muse_taste.lab` add a ground-truth world. On real data, the
evaluator should report metrics on explicit-rating-only relevance as a separate column. That is
cheap and worth doing next.

## M7. RRF

Computed, never used in scoring (ENGINEERING_AUDIT E6). Mathematically, RRF makes sense when a
pool must be truncated *before* scoring and generator scores aren't comparable. Muse scores the
whole union, so RRF has nothing to do. Either truncate the pool by RRF (useful if the
candidate pool grows) or delete it and the generator weights.

## M8. Learned ranker

MAP logistic regression with a Gaussian prior centred on the hand weights, after a one-scalar
logit calibration. IPS position weights use the power law (1/(1+p))^0.7. Temporal holdout.

* Sound: the prior-centred MAP is a principled way to move from hand weights to data.
* The adoption rule accepted noise in 48% of pure-noise refits. Fixed with a paired bootstrap
  (5%).
* The examination exponent η = 0.7 is assumed. It can be estimated from the explore slots,
  which are already interleaved at varying positions, via the randomisation approach of
  Joachims et al. (2017) / Wang et al. (2018).
* IPS on ignored items with weight × p is a heuristic, not an unbiased estimator. The repo's own
  simulation notes the overcorrection.
* One global model (E8).

## M9. Exploration

Thompson sampling, explore slots = 12.5%, candidates with σ ≥ median σ and score above the
25th percentile, with a stretch bonus.

Closed-loop measurement (44 people, 40 days):

| | satisfaction | regret first 10 days | recovery after shift |
|---|---|---|---|
| no explore | **0.366** | **0.289** | 0.155 |
| current (12.5%, kernel σ) | 0.346 | 0.323 | 0.204 |
| 25% | 0.325 | 0.359 | **0.246** |
| 12.5%, belief σ | 0.355 | 0.312 | 0.229 |

Exploration buys faster recovery when taste changes abruptly, and costs list satisfaction
otherwise. In 40 days it produced no liked discoveries from unvisited genres. That is partly a
property of the simulated world (people's unvisited genres are disliked by construction), so
this audit can't claim exploration is useless. It can claim that its value is unproven, that it
is paid for in every list, and that the fixed 12.5% is not justified by anything measured.
Belief-based σ recovers about 40% of the satisfaction cost while keeping most of the recovery
benefit.

The principled next step is to make the explore share a function of expected information gain
rather than a constant. Information-directed sampling (Russo & Van Roy 2018) chooses the
action minimising regret²/information. With a GP the information gain of showing a title is
available in closed form: ½·log(1 + σ²_post/σ²_noise).

## M10. List construction

Steck calibration with an "other" bucket, MMR redundancy, one-per-franchise. These are
standard, well-cited methods, and correctly implemented. The constants λ_cal = 0.35,
λ_red = 0.30, OTHER_SHARE = 0.05 and the ×4 scaling of the calibration gain are unvalidated.
They control the accuracy/diversity trade-off, and the offline table shows they cost ~0 nDCG
while adding +0.17 ILD on this world. That is a reasonable operating point, but it was not
chosen.

## Satiation and evolution (`evolution.py`)

Leaky-bucket satiation against a personal steady state, short/long-rate lifecycle ratios,
Dirichlet-smoothed rhythms. The modelling is reasonable and its citations fit. Two notes. The
lifecycle labels (emerging/fading) are thresholded ratios with no uncertainty. A CUSUM or
Bayesian online change-point detector (Adams & MacKay 2007) on per-interest engagement would
give "is this interest really fading" a false-alarm rate. Second, the offline evaluation of
evolution in the repo measures it against consumption-based relevance (M6).
