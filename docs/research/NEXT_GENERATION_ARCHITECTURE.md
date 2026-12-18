# Next-generation Muse: architecture

**Principle: evolve, don't replace.** The audit found the existing engine well built. It has
per-title signals, canonical identity, a pure scoring library shared by the worker, API and
evaluator, faithful explanations, calibrated and diverse lists, a question queue and
encryption everywhere. What it lacks is a *probabilistic core*: a single representation of
what Muse believes about a person, with uncertainty, that everything else reads. This document
describes that core and the staged path to it. Each stage says what's done, what evidence
supports it, and how its success will be measured.

```
                     ┌──────────────── observations ────────────────┐
 events ─▶ signals ─▶│ value y_i, precision π_i = conf_i·decay_i,    │
                     │ provenance (organic | recommended | asked),   │
                     │ kind (explicit | implicit | answer | pairwise)│
                     └───────────────┬───────────────────────────────┘
                                     ▼
          ┌────────────────────── belief (per person, per domain) ──────────────────────┐
          │  f(x) ~ GP(m0, k_dir + k_loc)       posterior mean μ(x), std σ(x), P(like)    │
          │  k_dir: preference directions (cross-genre "reasons")                        │
          │  k_loc: neighbourhoods (this director, this album)                           │
          │  hyperparameters + feature mix: hierarchical (household / global prior)      │
          └──────┬───────────────────────────┬──────────────────────────┬────────────────┘
                 ▼                           ▼                          ▼
   interests (clusters) for          ranking (named linear        exploration & questions:
   retrieval, list composition,      features, learned per        information gain from σ(x),
   explanation ("Because you         person with a global prior;  adaptive explore share,
   like slow Nordic crime")          belief μ as one feature)     this-or-that by variance reduction
                 └──────────────┬────────────┘                          │
                                ▼                                       │
               calibrated / MMR / franchise re-rank  ◀──────────────────┘
                                ▼
         list + explanations (each reason = a real contribution + its evidence + confidence)
                                ▼
         impressions (position, explore flag, provenance) ─▶ outcomes ─▶ learning
```

## 1. Rich personal taste modelling

| need | representation | status |
|---|---|---|
| long-term interests | Ward clusters on *undecayed* preference, importance from decayed weight | exists |
| short-term interests | short-term vector (3-day half-life) | exists |
| emerging and declining | per-interest lifecycle (rate ratios) → **change-point posterior** | stage 4 |
| underlying thematic preferences | **preference directions** (linear GP kernel on the centred embedding) | stage 1 done, stage 2 |
| content-specific | local GP kernel, exact tag affinities | done / exists |
| context-dependent | rhythms (Dirichlet-smoothed lifts), mood mode | exists |
| confidence and uncertainty | **GP posterior std per candidate**; 0 confidence without evidence | **done (stage 1)** |

The person is not a vector and not a list of genres. They are a *posterior over a preference
function*, with clusters as its readable summary.

## 2. Stages

### Stage 1: probabilistic belief, used for uncertainty. **Implemented, validated in simulation.**
* `shared/muse_taste/belief.py`: a heteroscedastic GP with precision = confidence × decay and a
  linear + local kernel. Profiles store the hyperparameters, the catalog centre and calibrated
  values (`TasteProfile.belief`).
* `ranking.UNCERTAINTY = "belief"`: σ and `confidence` come from the posterior.
  Thompson-sampled explore slots use it.
* Evidence: closed loop, satisfaction +0.008 [+0.003, +0.014], regret −0.011, recovery after a
  taste change +0.025 [+0.002, +0.048]. Scores are unchanged.
* Rollback: set `UNCERTAINTY = "kernel"`.
* API semantics: `confidence` is now "share of prior uncertainty resolved". It is 0 for titles in
  regions with no evidence, which is where it used to report 0.5. Clients that show it as a bar
  will show emptier bars for unexplored areas. That is the honest reading.

### Stage 2: per-person feature mix (hierarchical ranker). **Implemented; helps alone, value in combination unproven.**
*Built*: `learn.fit_personal` (MAP, prior = shared weights, precision 32), `ranker_fit.fit_personals`, sealed `ranker_model_user` (migration 017), `engine.user_weights`. *Measured* (EXPERIMENTS part 2): alone +0.005 / +0.004 satisfaction, +0.016 / +0.013 over the last 20 days; on top of stages 3+4, −0.002 / +0.004 (n.s.). A loose prior (2) conflicted with "good pick?" labels. The original design follows.
The offline per-type table shows the best scoring mix depends on the person: belief/direction
features gain +0.10–0.12 nDCG for attribute-driven tastes and lose up to −0.19 for changing
tastes. Per-person selection by temporal validation was too noisy (+0.004, n.s.). The
principled fix pools strength: weights wᵤ ~ N(w_global, τ²I), fitted by MAP on each person's
impressions with the global fit as prior. This extends `learn.py`'s existing "prior centred on
hand weights" one level. Little data per person keeps the global mix. Consistent personal
evidence moves it.
*Test*: online loop with impression-based refits, per person type. Success = no type worse
than the global ranker, and attribute-driven types reaching the GP-alone level.

### Stage 3: provenance and satisfaction labels. **Implemented, validated in simulation.**
*Built*: `signals.mark_provenance` (worker reads the user's own impression log), `RECOMMENDED_CONFIDENCE = 0.5` with preference shrink, `questions.pick_questions` (answered via the onboarding body). *Measured*: a confidence-only discount did nothing because scores use preference. With the shrink: neutral when finishing is unbiased, +0.010 when people over-finish suggestions. Combined with stage 4: +0.017 / +0.028. The 30% answer rate is an assumption. The original design follows.
* Tag every consumption *organic* (found by the person), *recommended* (followed an impression
  within a window) or *asked* (answered a question).
* Recommended consumption gets lower precision as evidence of taste. Exposure creates liking
  and anchoring (HUMAN_PREFERENCE_RESEARCH §4; Chaney et al. 2018).
* Add a sparse one-tap question on consumed recommendations ("good pick?") through the existing
  queue. It's the only label that measures satisfaction independently of consumption.
  `evaluate.py` gains an explicit-only relevance column.
*Test*: in the simulator, add a mere-exposure term to utility and check that provenance
discounting keeps the belief closer to true utility.

### Stage 4: adaptive exploration and change detection. **Information-directed choice implemented and validated in simulation; change-point detection not built.**
*Built*: `rerank._ids_choose` with a similarity-discounted information gain, slots reserved before list composition, `EXPLORE_MODE = "ids"`, threshold 0.3. *Measured*: +0.012 / +0.013 satisfaction, explore hit rate 0.32 vs 0.15. Two fixed Thompson slots lose −0.008 / −0.009, so the method matters, not the count. On its own it narrows lists (ILD −0.04); combined with stage 3 this mostly disappears. The threshold rarely binds, so adaptive *frequency* is not demonstrated. The original design follows.
* Replace the fixed explore share with information-directed selection. An explore slot is used
  when the information gain ½·log(1+σ²/σ²_noise) per unit of expected regret beats the
  threshold set by the explore dial. The dial changes meaning from "% of slots" to "how much
  regret per unit of learning I accept".
* Bayesian online change-point detection per interest (Adams & MacKay 2007) replaces
  threshold lifecycle labels. A detected change raises exploration temporarily. Recovery after
  a shift is the one place exploration measurably paid off.
*Test*: online loop. Target: no-explore satisfaction in stable periods and 25%-explore
recovery after shifts.

### Stage 5: cross-domain intelligence. **Proposed, deliberately conservative.**
Embeddings of films, tracks and books are not directly comparable, even from one text model:
document styles differ, and audio lives in CLAP space. Transfer through **named attributes**
instead:
1. A shared descriptor vocabulary: mood, pace, darkness, complexity, warmth, energy. It's
   already partly present (LLM tone descriptors for video; CLAP-named sound facets for music).
2. Per domain, project items onto the descriptors: text-embedding similarity to descriptor
   prompts for documents, CLAP text–audio similarity for music.
3. A person's *direction* in descriptor space, learned in one domain, becomes a weak prior
   (low precision) for another domain's belief. That's the GP prior mean
   m₀(x) = β·⟨d_person, descriptors(x)⟩, with β learned only from people who use both domains.
4. Explanations name the attribute: "dark, slow and atmospheric, like the films you love".
*Test*: requires real multi-domain users. Measure held-out explicit likes in domain B, with
vs. without a domain-A prior. Cold-start in B is the interesting case.

## 3. Intelligent discovery

Discovery = relevance × novelty, chosen for a defensible reason:
* **directed**: candidates just beyond an interest's edge (stretch band), or high on a
  preference direction in a region never visited (stage 2);
* **uncertain but promising**: high P(like) upper quantile, high information gain (stage 4);
* **rare enough**: adaptive share, never more than a row's explore slots;
* **explained**: "Something different: it's slow and cerebral like your favourites, from a genre
  you haven't tried".

## 4. Adaptive learning without overreacting

* Request time: new events fold in immediately (`fold_recent`, now idempotent and consistent).
* One event moves the posterior by its precision. A single dutiful completion is a weak
  observation. One explicit thumbs-down is a strong, local one. A binge is one title, through
  per-title signals.
* Old evidence loses precision, not sign.
* Weight re-fits are adopted only when the held-out gain clears a paired bootstrap interval
  (implemented; noise adoption fell from 48% to 5%).

## 5. Explainability

Every recommendation can state:

| question | source |
|---|---|
| why it was recommended | top contributions of the linear score (exists, exact) |
| which preferences influenced it | interest / tag / anchor ids (exists, correctable) |
| which observations support it | **the anchors with the largest GP weights αᵢ·k(x, xᵢ)**. The posterior mean is exactly Σᵢ αᵢ k(x, xᵢ), so these are faithful, not invented (stage 1 makes this available; API exposure proposed) |
| how confident Muse is | posterior std → `confidence` (done) |
| what makes it different from familiar picks | stretch / explore flag + novelty vs. history (exists; add the attribute named in stage 5) |

## What will not change

* Event schema, append-only store, encryption, adapters and identity resolution.
* The pure-library structure: the worker, API, evaluator and simulator all run the same code.
* Calibrated / MMR / franchise re-ranking. It measurably drives list quality.
* No deep sequence models. The data volume doesn't support them, and the experiments give no
  reason to want them.
