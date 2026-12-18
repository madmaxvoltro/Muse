"""A probabilistic belief about how much a person would like a title, with honest uncertainty.

What the rest of the ranker lacks
---------------------------------
`ranking.py` measures uncertainty with a kernel-weighted *count* of judged titles near a
candidate. That has three problems (docs/research/MATHEMATICAL_AUDIT.md, M3):

1. A region with no evidence at all reports confidence 0.5, not 0.
2. Ten near-duplicate anchors count as ten independent observations, so correlated evidence
   (one franchise, one director's filmography, one album) looks like certainty.
3. Every observation is equally reliable: a finished film, an explicit thumbs-down and a
   watchlist entry move it the same way, and the result is not a probability.

The model
---------
Latent preference f(x) over the embedding space is a Gaussian process (Rasmussen & Williams,
*Gaussian Processes for Machine Learning*, MIT Press 2006) with prior mean 0 ("indifferent")
and the kernel

    k(x, x') = s_lin^2 * <x - mu, x' - mu>  +  s_loc^2 * exp(-(1 - cos(x, x')) / ell^2)

* The **linear** part is Bayesian linear regression on the (catalog-centred) embedding. It
  finds *directions* of preference that cross clusters: if someone likes cerebral thrillers,
  cerebral sci-fi and cerebral documentaries, the shared "cerebral" direction is learned once
  and transfers to a genre they have never touched. Clustering (profile.py) cannot do that.
* The **local** part is a squared-exponential kernel on the sphere. It captures taste that is
  specific to a neighbourhood ("this director, but not that one").

Each judged title is one noisy observation y_i of f(x_i) with its *own* noise variance:

    sigma_i^2 = NOISE_SCALE / (confidence_i * decay_i)

`confidence` is already Muse's evidence mass per title (signals.py; Hu, Koren & Volinsky 2008),
so an explicit rating is a precise observation and a half-watched film a vague one. Time
decay inflates the noise instead of shrinking the preference: an old judgement becomes
*less certain*, not *less positive* (the discounting of a dynamic linear model, West &
Harrison, *Bayesian Forecasting and Dynamic Models*, 1997; the power prior of Ibrahim & Chen,
Statistical Science 2000). Correlated observations are handled by the GP itself: the
posterior variance k(x,x) - k_x^T (K + S)^-1 k_x gains little from a tenth near-duplicate.

Output per candidate: posterior mean, posterior standard deviation, P(like) = P(f > tau)
under the posterior predictive, and the effective number of observations behind it.

Implicit-to-explicit calibration
--------------------------------
"Finished it" is not "liked it" (docs/research/HUMAN_PREFERENCE_RESEARCH.md). signals.py
gives every completed-but-unrated title preference 1.0. When a person has also *rated* titles
they finished, `calibrate_implicit` learns what finishing means for *them*: the shrunk mean of
their explicit preference over rated-and-finished titles replaces the constant. A
completionist who finishes everything and rates half of it "meh" gets a lower value than
someone who abandons whatever doesn't grab them. Ratings are missing not at random (Marlin &
Zemel, RecSys 2009), so the estimate is shrunk toward the default with CAL_PRIOR_N
pseudo-observations.

Cost: O(n^3) once per profile for n <= MAX_OBS anchors (a 400x400 Cholesky is ~5 ms) and
O(n) per candidate. numpy only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from .profile import unit

MAX_OBS = 400
LIKE_THRESHOLD = 0.5  # in preference units: signals.py gives a thumbs up 1.0, a completed film 1.0, "meh" ~0.25
# Defaults chosen by marginal likelihood on the synthetic benchmark (docs/research/EXPERIMENTS.md),
# re-chosen per person by `fit_hyper` when there are enough observations.
DEFAULT_HYPER = {"s_lin": 1.0, "s_loc": 0.8, "ell": 0.5, "noise": 0.6, "mean": -0.8}
# Type-II ML (fit_hyper) is OFF by default: on held-out synthetic people it chose worse
# hyperparameters than the defaults (nDCG@10 0.628 vs 0.653, EXPERIMENTS.md). Positive-only,
# self-selected evidence makes the marginal likelihood a poor guide.
FIT_HYPER = False
HYPER_GRID = {
    "s_lin": (0.5, 1.0, 2.0),
    "s_loc": (0.4, 0.8),
    "ell": (0.35, 0.5, 0.7),
    "noise": (0.3, 0.6, 1.2),
}
MIN_OBS_FOR_FIT = 25
CAL_PRIOR_N = 5.0  # pseudo-observations behind the default meaning of "finished it"
DEFAULT_COMPLETED_PREF = 1.0
# Series (saturating episode curve) and tracks (log listens) don't use the 1.0 base for
# "finished", so the substitution below would be meaningless for them.
NOT_CALIBRATED = ("series", "track")


@dataclass
class Observation:
    key: str
    vector: np.ndarray
    value: float  # observed preference (signals.ItemSignal.preference, possibly calibrated)
    precision: float  # confidence x decay: how much this observation is worth


@dataclass
class BeliefPrediction:
    mean: np.ndarray
    std: np.ndarray
    p_like: np.ndarray
    prior_std: np.ndarray
    n_eff: np.ndarray  # prior variance / posterior variance - 1: how many "clean" observations this is worth


class Belief:
    """GP posterior over latent preference. Build once per (profile, request); predict many."""

    def __init__(self, obs: list[Observation], center: np.ndarray | None, hyper: dict[str, float] | None = None):
        self.hyper = {**DEFAULT_HYPER, **(hyper or {})}
        obs = sorted(obs, key=lambda o: -o.precision)[:MAX_OBS]
        self.keys = [o.key for o in obs]
        self.n = len(obs)
        self.center = None if center is None else np.asarray(center, dtype=np.float64)
        if self.n == 0:
            self.X = np.zeros((0, 1))
            return
        self.X = unit(np.stack([np.asarray(o.vector, dtype=np.float64) for o in obs]))
        # Prior mean: what an untouched title is believed to be worth. Evidence is positive-
        # only and self-selected (people watch what they expect to like), so the data cannot
        # tell us this; it is a population prior. -0.8 makes the prior P(like) of an untouched
        # title ~15% (Phi((-0.8 - 0.5) / ~1.24)), an assumed base rate, not a measured one.
        self.m0 = float(self.hyper.get("mean", 0.0))
        self.y = np.array([o.value for o in obs], dtype=np.float64) - self.m0
        prec = np.maximum(np.array([o.precision for o in obs], dtype=np.float64), 1e-3)
        self.noise = self.hyper["noise"] / prec
        K = self._k(self.X, self.X) + np.diag(self.noise)
        self.L = np.linalg.cholesky(K + 1e-8 * np.eye(self.n))
        self.alpha = _chol_solve(self.L, self.y)

    # ---- kernel -------------------------------------------------------------------------
    def _centred(self, X: np.ndarray) -> np.ndarray:
        return X - self.center[None, :] if self.center is not None else X

    def _k(self, A: np.ndarray, B: np.ndarray) -> np.ndarray:
        h = self.hyper
        lin = self._centred(A) @ self._centred(B).T
        cos = np.clip(A @ B.T, -1.0, 1.0)
        loc = np.exp(-(1.0 - cos) / (h["ell"] ** 2))
        return h["s_lin"] ** 2 * lin + h["s_loc"] ** 2 * loc

    def _kdiag(self, A: np.ndarray) -> np.ndarray:
        h = self.hyper
        c = self._centred(A)
        return h["s_lin"] ** 2 * np.einsum("ij,ij->i", c, c) + h["s_loc"] ** 2

    # ---- inference ------------------------------------------------------------------------
    def predict(self, X: np.ndarray, threshold: float = LIKE_THRESHOLD) -> BeliefPrediction:
        X = unit(np.asarray(X, dtype=np.float64))
        prior_var = self._kdiag(X)
        m0 = float(self.hyper.get("mean", 0.0))
        if self.n == 0:
            mean = np.full(len(X), m0)
            var = prior_var
        else:
            Ks = self._k(X, self.X)
            mean = m0 + Ks @ self.alpha
            v = np.linalg.solve(self.L, Ks.T)
            var = np.maximum(prior_var - np.einsum("ij,ij->j", v, v), 1e-9)
        std = np.sqrt(var)
        # P(f > tau) under the posterior of the latent preference.
        z = (mean - threshold) / np.maximum(std, 1e-9)
        p_like = 0.5 * (1.0 + _erf(z / math.sqrt(2.0)))
        n_eff = np.maximum(prior_var / var - 1.0, 0.0)
        return BeliefPrediction(mean=mean, std=std, p_like=p_like, prior_std=np.sqrt(prior_var), n_eff=n_eff)

    def log_marginal_likelihood(self) -> float:
        if self.n == 0:
            return 0.0
        return float(-0.5 * self.y @ self.alpha - np.log(np.diag(self.L)).sum() - 0.5 * self.n * math.log(2 * math.pi))


def _chol_solve(L: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.linalg.solve(L.T, np.linalg.solve(L, b))


def _erf(x: np.ndarray) -> np.ndarray:
    # Abramowitz & Stegun 7.1.26, |error| < 1.5e-7: avoids a scipy import on the request path.
    sign = np.sign(x)
    a = np.abs(x)
    t = 1.0 / (1.0 + 0.3275911 * a)
    y = 1.0 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * np.exp(-a * a)
    return sign * y


def fit_hyper(obs: list[Observation], center: np.ndarray | None, grid: dict[str, tuple] | None = None) -> dict[str, float]:
    """Type-II maximum likelihood over a small grid (evidence maximisation): the person's own
    data chooses how much of their taste is global direction vs local neighbourhood, and how
    noisy their signals are. Falls back to the defaults when there's too little data to tell."""
    if len(obs) < MIN_OBS_FOR_FIT:
        return dict(DEFAULT_HYPER)
    grid = grid or HYPER_GRID
    best, best_ll = dict(DEFAULT_HYPER), -math.inf
    for s_lin in grid["s_lin"]:
        for s_loc in grid["s_loc"]:
            for ell in grid["ell"]:
                for noise in grid["noise"]:
                    h = {"s_lin": s_lin, "s_loc": s_loc, "ell": ell, "noise": noise, "mean": DEFAULT_HYPER["mean"]}
                    try:
                        ll = Belief(obs, center, h).log_marginal_likelihood()
                    except np.linalg.LinAlgError:
                        continue
                    if ll > best_ll:
                        best, best_ll = h, ll
    return best


def calibrate_implicit(signals: dict, default: float = DEFAULT_COMPLETED_PREF, prior_n: float = CAL_PRIOR_N) -> float:
    """What finishing a title means for this person, learned from titles they finished *and*
    rated: shrunk mean of those explicit preferences (Bayesian average with prior_n
    pseudo-observations at the default). Returns the default without such titles."""
    vals = [s.preference for s in signals.values()
            if getattr(s, "completed", False) and getattr(s, "rated", False) and s.item_type not in NOT_CALIBRATED]
    if not vals:
        return default
    return float((sum(vals) + prior_n * default) / (len(vals) + prior_n))


def observations(
    signals: dict,
    vectors: dict[str, np.ndarray],
    now: datetime,
    calibrate: bool = True,
    exclude: set[str] | None = None,
) -> list[Observation]:
    """Judged titles -> GP observations. Completed-but-unrated titles take the person's
    calibrated meaning of "finished"; precision = confidence x time decay."""
    exclude = exclude or set()
    completed_value = calibrate_implicit(signals) if calibrate else DEFAULT_COMPLETED_PREF
    out: list[Observation] = []
    for k, s in signals.items():
        if k in exclude or k not in vectors:
            continue
        if s.preference == 0.0 and not s.explicit:
            continue
        value = s.preference
        if (calibrate and getattr(s, "completed", False) and not getattr(s, "rated", False) and not s.explicit
                and s.item_type not in NOT_CALIBRATED):
            # Replace the implicit part of a finished title's preference by its calibrated value.
            value = s.preference - DEFAULT_COMPLETED_PREF + completed_value
        out.append(Observation(k, vectors[k], float(np.clip(value, -2.0, 2.5)), float(s.confidence * s.decay(now))))
    return out


def from_anchors(anchors: list, anchor_vectors: dict[str, np.ndarray], values: dict[str, float] | None = None) -> list[Observation]:
    """Observations from a stored profile's anchors (request path). Anchors keep preference,
    confidence and decayed weight, so decay = weight / preference recovers the time discount;
    `values` holds the calibrated preference of finished-but-unrated titles."""
    values = values or {}
    out: list[Observation] = []
    for a in anchors:
        v = anchor_vectors.get(a.key)
        if v is None or not a.preference:
            continue
        decay = float(np.clip(a.weight / a.preference, 0.02, 1.0))
        out.append(Observation(a.key, v, float(np.clip(values.get(a.key, a.preference), -2.0, 2.5)), float(max(a.confidence, 0.1) * decay)))
    return out


def summarise(signals: dict, vectors: dict[str, np.ndarray], now: datetime, center: np.ndarray | None,
              exclude: set[str] | None = None, calibrate: bool = True, fit: bool | None = None) -> dict:
    """What the stored profile keeps so the request path can rebuild the belief cheaply:
    hyperparameters chosen on this person's data, the catalog centre, and calibrated values."""
    obs = observations(signals, vectors, now, calibrate=calibrate, exclude=exclude)
    fit = FIT_HYPER if fit is None else fit
    hyper = fit_hyper(obs, center) if fit else dict(DEFAULT_HYPER)
    values = {o.key: round(o.value, 4) for o in obs if o.key in signals and abs(o.value - signals[o.key].preference) > 1e-6}
    return {
        "hyper": hyper,
        "center": None if center is None else [round(float(x), 5) for x in np.asarray(center).ravel()],
        "values": values,
        "completed_value": round(calibrate_implicit(signals), 4) if calibrate else DEFAULT_COMPLETED_PREF,
        "n_obs": len(obs),
    }


def for_profile(profile, anchor_vectors: dict[str, np.ndarray], fallback_center: np.ndarray | None = None) -> Belief:
    """The belief behind a stored profile (profile.belief from summarise(), or defaults for
    profiles written before it existed)."""
    b = getattr(profile, "belief", None) or {}
    center = np.asarray(b["center"], dtype=np.float64) if b.get("center") else fallback_center
    return Belief(from_anchors(profile.anchors, anchor_vectors, b.get("values")), center, b.get("hyper"))


# ---- per-person model selection -----------------------------------------------------------------

WEIGHT_CHOICES = (0.0, 0.5, 1.5)
MIN_VALIDATION_POSITIVES = 4
VALIDATION_FRAC = 0.25


def select_weight(
    signals: dict,
    vectors: dict[str, np.ndarray],
    background: dict[str, np.ndarray],
    now: datetime,
    center: np.ndarray | None,
    tags: dict | None = None,
    tag_df: dict | None = None,
    catalog_size: int = 1000,
    baseline: float | None = None,
    choices: tuple[float, ...] = WEIGHT_CHOICES,
) -> tuple[float, dict]:
    """How much should *this* person's ranking lean on the belief? Neither model wins for
    everyone (EXPERIMENTS.md: the GP is far better when taste follows an attribute across
    genres, far worse when taste changes fast), so it is chosen per person by temporal
    validation on their own history: rebuild the profile without their most recent quarter of
    judged titles, then measure how well each weight ranks the liked ones among the disliked
    ones and a background sample of untouched titles (AUC). Ties keep the lower weight.
    Uses only the person's own events; returns (weight, report)."""
    from .profile import build_profile
    from .ranking import CandidateInput, score_candidates

    judged = sorted((s.last_ts, k) for k, s in signals.items() if k in vectors and s.last_ts is not None and (s.seen or s.explicit))
    n_val = max(int(len(judged) * VALIDATION_FRAC), 3 * MIN_VALIDATION_POSITIVES)
    if len(judged) < 2 * n_val:
        return 0.0, {"reason": "not enough history", "n": len(judged)}
    val_keys = [k for _, k in judged[-n_val:]]
    cut = judged[-n_val][0]
    train = {k: s for k, s in signals.items() if s.last_ts is not None and s.last_ts < cut}
    # Validate on what the person *said* where possible: finishing a title is weak, biased
    # evidence of liking it (EXPERIMENTS.md: selecting on consumption labels picked the wrong
    # model for heavy users), an explicit rating is not.
    pos = [k for k in val_keys if signals[k].preference > LIKE_THRESHOLD and signals[k].explicit]
    neg = [k for k in val_keys if signals[k].preference <= 0]
    label_kind = "explicit"
    if len(pos) < MIN_VALIDATION_POSITIVES:
        pos = [k for k in val_keys if signals[k].preference > LIKE_THRESHOLD]
        label_kind = "implicit"
    bg = [k for k in background if k not in signals][:300]
    if len(pos) < MIN_VALIDATION_POSITIVES or not train:
        return 0.0, {"reason": "too few recent likes", "n_pos": len(pos)}
    allvec = {**background, **vectors}
    prof = build_profile("validation", "validation", train, allvec, tags, tag_df, catalog_size=catalog_size, baseline=baseline, now=cut, center=center)
    keys = pos + neg + bg
    cands = [CandidateInput(key=k, vector=allvec[k], tags=(tags or {}).get(k, [])) for k in keys]
    labels = np.array([1.0] * len(pos) + [0.0] * (len(neg) + len(bg)))
    report: dict = {"n_pos": len(pos), "n_neg": len(neg), "n_background": len(bg), "labels": label_kind, "auc": {}}
    best_w, best_auc = 0.0, -1.0
    for wb in choices:
        scored = score_candidates(prof, cands, anchor_vectors=allvec, weights={"belief": wb})
        sc = np.array([s.score for s in scored])
        a = _auc(sc, labels)
        report["auc"][str(wb)] = round(a, 4)
        if a > best_auc + 1e-9:
            best_w, best_auc = wb, a
    return best_w, report


def _auc(scores: np.ndarray, labels: np.ndarray) -> float:
    pos, neg = scores[labels > 0.5], scores[labels <= 0.5]
    if len(pos) == 0 or len(neg) == 0:
        return 0.5
    return float(((pos[:, None] > neg[None, :]).sum() + 0.5 * (pos[:, None] == neg[None, :]).sum()) / (len(pos) * len(neg)))
