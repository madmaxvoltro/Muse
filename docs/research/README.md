# Muse research: final report

| document | contents |
|---|---|
| [ENGINEERING_AUDIT.md](ENGINEERING_AUDIT.md) | data flow, 10 findings with file:line, fixes, test status |
| [MATHEMATICAL_AUDIT.md](MATHEMATICAL_AUDIT.md) | every model in the pipeline against ten questions |
| [HUMAN_PREFERENCE_RESEARCH.md](HUMAN_PREFERENCE_RESEARCH.md) | how taste forms and changes, and what behaviour can and can't reveal |
| [ACADEMIC_RESEARCH.md](ACADEMIC_RESEARCH.md) | 13 research directions, verdicts, references |
| [NEXT_GENERATION_ARCHITECTURE.md](NEXT_GENERATION_ARCHITECTURE.md) | the probabilistic core and the staged path, with the status of each stage |
| [EXPERIMENTS.md](EXPERIMENTS.md) | ground-truth simulator. Part 1: offline + 40-day loop. Part 2: the next stages, 60-day loop |

Everything measured here is **simulated**. No number in this report comes from real people.

## 1. Executive summary

**Part 1 (audit).**
* Five real bugs found and fixed, with regression tests:
  * imported history silently skipped;
  * fresh feedback hidden during a worker cycle;
  * contradictory judgements kept at request time;
  * ranker refits adopting noise 48% of the time;
  * a test that hardcoded the CI database port.
* Evaluation measured consumption, not satisfaction, so I built a ground-truth simulator.
* What it showed:
  * The shipping ranker is accurate but no more so than a single mean vector. Its value is
    diversity.
  * A Bayesian belief model's uncertainty became the exploration source.

**Part 2 (next stages).** Three of the four proposed stages are now built in production code
and tested on people the settings were never tuned on (88 people × 60 days, two worlds):
* **Stage 2, per-person ranker**: each person's ranking weights are fitted to their own
  impressions, pulled toward the household's.
* **Stage 3, provenance and "good pick?"**: titles found through Muse count for less as taste
  evidence, and Muse asks whether they were good picks.
* **Stage 4, information-directed exploration**: explore a title when what Muse would learn is
  worth what the slot costs.

Together, against the system before this work:
* satisfaction **+0.025 [+0.017, +0.033]** and **+0.027 [+0.021, +0.035]** (about +8% relative);
* regret **−0.037** and **−0.042**;
* the utility of accepted picks 0.47 → 0.50;
* 67 and 72 of 88 people better off, and every one of the 11 person types better on
  average in both worlds (+0.005 to +0.075).

The cost: lists are slightly less diverse (ILD 0.86 → 0.84).

## 2. Rating

My judgement, on the evidence above. 10 = as good as this problem allows at household scale.

| aspect | before | after | why |
|---|---|---|---|
| engineering quality | 7.5 | **8.5** | already careful (pure scoring library, encryption, least privilege). The five bugs are fixed and tested, the suite has gone from 141 + 1 failing to 169 passing, and the new storage is sealed with grants. Open: dedupe race (E3), E1 only mitigated |
| statistical soundness | 5 | **7** | uncertainty is now a real posterior, old evidence loses precision rather than flipping sign, refits need significance, and recommended consumption is discounted. Still heuristic: tag affinities, lifecycle thresholds, raw GP probabilities (ECE 0.10) |
| recommendation quality (simulated) | 6 | **7** | +8% satisfaction, −9% regret, explore hits doubled. Accuracy gains come from better *choices*, not a better taste model; the belief mean still doesn't improve ranking |
| exploration and discovery | 4 | **6.5** | exploration used to lose to no exploration. Now it beats it (+0.008 / +0.011) and keeps diversity. Not shown: adaptive *frequency*, cross-genre discovery (the simulator can't produce it), change-point detection |
| evaluation and evidence | 3 | **7.5** | ground truth, tuning/test split, paired CIs, two worlds, controls (2 fixed slots), negative results reported. Missing: any real-user signal |
| explainability | 7.5 | **7.5** | unchanged. GP anchor attributions are possible but not exposed yet |
| privacy | 9 | **9** | new per-person weights are sealed; provenance uses only the user's own impression log; nothing leaves the server |
| validated on real people | 0 | **0** | nothing yet. This is the biggest gap and the next thing to fix |
| **overall** | **6** | **7.5** | the remaining distance to 9 is real-user validation, calibrated probabilities, and the stage-4/5 items not built |

## 3. What changed, by stage

| change | status | evidence (held-out simulation, vs part-1 system) | switch |
|---|---|---|---|
| belief σ for exploration (stage 1) | shipped | explore hit rate +0.05; satisfaction +0.004 / +0.000 (weaker than part 1's +0.008) | `ranking.UNCERTAINTY` |
| information-directed exploration (stage 4) | **shipped (default)** | alone +0.012 / +0.013; 2 fixed slots −0.008 / −0.009 (control) | `rerank.EXPLORE_MODE` |
| provenance + preference shrink (stage 3) | **shipped (default)** | alone +0.005 / +0.010*; neutral when finishing is unbiased | `signals.RECOMMENDED_CONFIDENCE` |
| "good pick?" question (stage 3) | **shipped** | alone +0.004 / +0.004 (n.s.); with exploration and provenance +0.017 / +0.028 | question queue (optional by design) |
| per-person ranker (stage 2) | **shipped (switchable)** | alone +0.005* / +0.004; on top of the rest −0.002 / +0.004 (n.s.) | `MUSE_PERSONAL_RANKER` |
| change-point lifecycle (stage 4) | not built | – | – |
| attribute-based cross-domain (stage 5) | not built | needs real multi-domain users | – |

(* = CI excludes 0; "a / b" = the two worlds, where finishing is unbiased / people over-finish suggestions.)

**Bugs found and fixed while building part 2:**
* Provenance as a confidence discount alone had no effect, because scores use preference.
* A loose per-person prior clashed with "good pick?" labels.
* Information-directed exploration took slots from where calibration places minority
  interests. A unit test caught it.
* It also favoured near-duplicates of the dominant interest. Fixed with a similarity-discounted
  information gain.
* The first parallel runs thrashed because of thread oversubscription.

## 4. Classification of claims

| | items |
|---|---|
| theoretical only | change-point lifecycle, cross-domain attribute priors, GP-based explanations, tag-affinity fixes, position-bias estimation |
| implemented, not effective | per-person meaning of "finished" (calibrate_implicit), per-person belief-weight selection, belief mean as ranking feature |
| implemented, validated in simulation | belief σ; information-directed exploration; provenance with shrink; "good pick?" (in combination); per-person ranker (alone); E1/E2/E4/E7/E10 fixes |
| needs real-user validation | **all modelling results above**, the 30% answer rate assumption, and whether real people over-finish suggestions (which world holds) |

## 5. Remaining weaknesses

* The simulator encodes assumptions: additive utility, linearly embedded attributes, softmax
  choosers, a power-law position bias and a guessed answer rate. Gains could shrink or grow on
  real people.
* Slightly narrower lists than before (ILD −0.016 to −0.024). Acceptable on this evidence, but
  worth watching.
* Raw GP probabilities are miscalibrated; don't show "x% match".
* No adaptive exploration *frequency*. The threshold rarely binds.
* Zero cross-genre "liked discoveries" for every strategy. In this world every person has
  touched every genre, so discovery-of-new-genres can't be measured here.
* E1 (very long transactions) and E3 (dedupe race) are still open.

## 6. What to do next

1. **Real-user validation**, in this order:
   * log explore-slot outcomes separately;
   * watch the "good pick?" answer rate and answers;
   * A/B `EXPLORE_MODE` and `MUSE_PERSONAL_RANKER` per user (both are one switch).
2. Explicit-only relevance in `evaluate.py`.
3. Change-point detection per interest, then test whether exploration frequency can adapt to it.
4. A simulator world with genuinely unseen regions and a mere-exposure term, to measure
   discovery and taste formation.
5. Calibrate exposed probabilities with the ranker's logistic link.

## Reproduce

```
PYTHONPATH=shared python research/run_experiments.py all          # part 1 (~12 min)
PYTHONPATH=shared python research/run_next_stages.py tune         # part 2 tuning (~17 min, 6 cores)
PYTHONPATH=shared python research/run_next_stages.py test --tag _final --strategies current current+kernel current+x0 current+x0.2 current+ids0.3 current+ask0.3+ids0.3+provw0.5 current+personal32+ask0.3+ids0.3+provw0.5
PYTHONPATH=shared python research/summarise.py research/results/next_test_final.json current+kernel
```
