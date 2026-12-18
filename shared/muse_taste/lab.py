"""Experiments on the synthetic world (simulation.py): the production ranking code, scored
against *true* satisfaction instead of consumption.

Two protocols:

* **offline**: build the profile from a person's organic history, rank every unseen title,
  compare with their true P(like) at the end of the history. Prediction (precision, recall,
  nDCG, MAP), calibration (Brier, log loss, ECE) and discovery (novelty, serendipity,
  intra-list diversity, coverage).
* **online**: a closed loop. Every simulated day the recommender serves a row (with its
  explore slots), the person scans it with position bias, maybe takes one, and the outcome
  feeds back. Measures satisfaction over time, regret against an oracle, discoveries, list
  turnover, and recovery after an abrupt change of taste.

Uncertainty: per-user metrics, paired differences against a reference strategy, 95%
percentile-bootstrap intervals over users (Efron & Tibshirani, *An Introduction to the
Bootstrap*, 1993). Run `python research/run_experiments.py` for the tables in
docs/research/EXPERIMENTS.md.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import timedelta

import numpy as np

from . import belief as bel
from . import ranking
from .profile import build_profile, mean_taste_vector, normalise_sim, unit
from .ranking import CandidateInput, score_candidates
from .rerank import daily_seed, intra_list_diversity, select
from .signals import SignalEvent, aggregate
from .simulation import (
    ARCHETYPES, GENRES, HISTORY_DAYS, LIKE_UTILITY, NOW, World, consume, history, organic_pick, p_like, persona, respond, utility,
)

K = 10


# ---- metrics -------------------------------------------------------------------------------


def precision_at_k(ranked: list[str], truth: dict[str, float], k: int = K) -> float:
    """Expected precision: mean true P(like) of the top k."""
    return float(np.mean([truth[x] for x in ranked[:k]])) if ranked else 0.0


def recall_at_k(ranked: list[str], relevant: set[str], k: int = K) -> float:
    return len(set(ranked[:k]) & relevant) / max(min(len(relevant), k), 1) if relevant else 0.0


def ndcg_at_k(ranked: list[str], truth: dict[str, float], k: int = K) -> float:
    gains = [truth[x] for x in ranked[:k]]
    dcg = sum(g / math.log2(i + 2) for i, g in enumerate(gains))
    ideal = sorted(truth.values(), reverse=True)[:k]
    idcg = sum(g / math.log2(i + 2) for i, g in enumerate(ideal))
    return dcg / idcg if idcg else 0.0


def ap_at_k(ranked: list[str], relevant: set[str], k: int = K) -> float:
    hits, s = 0, 0.0
    for i, x in enumerate(ranked[:k]):
        if x in relevant:
            hits += 1
            s += hits / (i + 1)
    return s / max(min(len(relevant), k), 1) if relevant else 0.0


def brier(p: np.ndarray, q: np.ndarray) -> float:
    """Expected Brier score when the outcome is Bernoulli(q): (p - q)^2 + q(1 - q)."""
    return float(np.mean((p - q) ** 2 + q * (1 - q)))


def log_loss(p: np.ndarray, q: np.ndarray) -> float:
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return float(np.mean(-(q * np.log(p) + (1 - q) * np.log(1 - p))))


def ece(p: np.ndarray, q: np.ndarray, bins: int = 10) -> float:
    """Expected calibration error (Naeini, Cooper & Hauskrecht, AAAI 2015) with expected
    outcomes q in place of sampled labels (lower variance, same expectation)."""
    idx = np.minimum((p * bins).astype(int), bins - 1)
    e = 0.0
    for b in range(bins):
        m = idx == b
        if m.any():
            e += m.mean() * abs(p[m].mean() - q[m].mean())
    return float(e)


def novelty(rec: list[str], history_keys: list[str], world: World, baseline: float) -> float:
    if not rec or not history_keys:
        return 1.0
    H = world.matrix(history_keys)
    R = world.matrix(rec)
    return float(np.mean(1.0 - np.clip(normalise_sim(R @ H.T, baseline), 0, 1).max(1)))


def serendipity(rec: list[str], world: World, history_keys: list[str], liked: set[str]) -> float:
    """Unexpected *and* liked (Ge, Delgado-Battenfeld & Jannach, RecSys 2010): share of the
    list the person truly likes from a genre outside the two they consumed most."""
    counts = np.bincount([world.genre_of[k] for k in history_keys], minlength=len(GENRES))
    usual = set(np.argsort(-counts)[:2].tolist())
    return float(np.mean([(k in liked) and (world.genre_of[k] not in usual) for k in rec])) if rec else 0.0


def bootstrap_ci(x: np.ndarray, n: int = 2000, seed: int = 0) -> tuple[float, float, float]:
    rng = np.random.default_rng(seed)
    x = np.asarray(x, dtype=np.float64)
    if len(x) == 0:
        return 0.0, 0.0, 0.0
    means = x[rng.integers(0, len(x), (n, len(x)))].mean(1)
    return float(x.mean()), float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


# ---- strategies ------------------------------------------------------------------------------


@dataclass
class Ctx:
    world: World
    signals: dict
    now: object
    unseen: list[str]
    profile: object
    history_keys: list[str]
    seed: int = 0


@dataclass
class Output:
    ranked: list[str]
    head: list[str]
    probs: np.ndarray | None = None  # aligned with ctx.unseen
    scores: np.ndarray | None = None  # aligned with ctx.unseen
    head_scored: list = field(default_factory=list)


def _cands(ctx: Ctx) -> list[CandidateInput]:
    w = ctx.world
    return [
        CandidateInput(key=k, vector=w.vectors[k], tags=w.tags[k], vote_average=w.catalog[k]["vote_average"], vote_count=w.catalog[k]["vote_count"],
                       payload={"collection_id": None, "year": w.catalog[k]["year"]})
        for k in ctx.unseen
    ]


def _belief(ctx: Ctx, **flags) -> bel.Belief:
    calibrate = flags.get("calibrate", True)
    obs = bel.observations(ctx.signals, ctx.world.vectors, ctx.now, calibrate=calibrate)
    if flags.get("homoscedastic"):
        obs = [bel.Observation(o.key, o.vector, o.value, 1.0) for o in obs]
    hyper = bel.fit_hyper(obs, ctx.world.center) if flags.get("fit", bel.FIT_HYPER) else dict(bel.DEFAULT_HYPER)
    if flags.get("no_linear"):
        hyper = {**hyper, "s_lin": 1e-6}
    if flags.get("no_local"):
        hyper = {**hyper, "s_loc": 1e-6}
    return bel.Belief(obs, ctx.world.center, hyper)


def run(name: str, ctx: Ctx, explore_ratio: float = 0.0, surface_day: int = 0, weights: dict | None = None,
        uncertainty: str | None = None, explore_mode: str | None = None, ids_threshold: float | None = None) -> Output:
    w = ctx.world
    keys = ctx.unseen
    if name == "random":
        rng = np.random.default_rng(ctx.seed)
        order = list(rng.permutation(len(keys)))
        ranked = [keys[i] for i in order]
        return Output(ranked, ranked[:K], scores=-np.argsort(order).astype(float))
    if name == "popularity":
        sc = np.array([ranking.bayesian_rating(w.catalog[k]["vote_average"], w.catalog[k]["vote_count"]) for k in keys])
        ranked = [keys[i] for i in np.argsort(-sc)]
        return Output(ranked, ranked[:K], scores=sc)
    if name == "mean":
        v = mean_taste_vector(ctx.signals, w.vectors, ctx.now)
        sc = w.matrix(keys) @ v if v is not None else np.zeros(len(keys))
        ranked = [keys[i] for i in np.argsort(-sc)]
        return Output(ranked, ranked[:K], scores=sc)
    if name.startswith("belief"):
        flags = {
            "belief": {}, "belief-nolinear": {"no_linear": True}, "belief-nolocal": {"no_local": True},
            "belief-homoscedastic": {"homoscedastic": True}, "belief-nocalibration": {"calibrate": False},
            "belief-defaulthyper": {"fit": False}, "belief-fithyper": {"fit": True},
        }[name]
        pred = _belief(ctx, **flags).predict(w.matrix(keys))
        ranked = [keys[i] for i in np.argsort(-pred.p_like)]
        return Output(ranked, ranked[:K], probs=pred.p_like, scores=pred.mean)
    # production pipeline variants: "current", "current+belief@<w>", "current+beliefsigma"
    over_w, over_u = weights, uncertainty
    weights, uncertainty, belief_obj = None, "kernel", None
    if name == "current+belief@auto":
        rng = np.random.default_rng(ctx.seed + 99)
        bg_keys = [w.keys[i] for i in rng.choice(len(w.keys), 300, replace=False)]
        wb, _ = bel.select_weight(ctx.signals, w.vectors, {k: w.vectors[k] for k in bg_keys}, ctx.now, w.center, w.tags, None,
                                  catalog_size=len(w.keys), baseline=ctx.profile.baseline)
        weights = {"belief": wb}
        uncertainty = "kernel"
    elif name.startswith("current+belief@"):
        wb = float(name.split("@", 1)[1])
        weights = {"belief": wb}
        uncertainty = "belief"
    elif name == "current+beliefsigma":
        uncertainty = "belief"
    elif name != "current":
        raise ValueError(name)
    if over_w is not None:
        weights = {**(weights or {}), **over_w}
    if over_u is not None:
        uncertainty = over_u
    if uncertainty == "belief" or (weights or {}).get("belief"):
        belief_obj = bel.for_profile(ctx.profile, w.vectors, fallback_center=w.center)
    scored = score_candidates(ctx.profile, _cands(ctx), anchor_vectors=w.vectors, weights=weights, belief=belief_obj, uncertainty=uncertainty)
    by_key = {s.key: s for s in scored}
    scored.sort(key=lambda s: -s.score)
    head = select(scored[:200], ctx.profile, limit=K, explore_ratio=explore_ratio, seed=daily_seed(ctx.profile.user_id, "sim", None) + surface_day,
                  explore_mode=explore_mode, ids_threshold=ids_threshold)
    head_keys = [s.key for s in head]
    hs = set(head_keys)
    ranked = head_keys + [s.key for s in scored if s.key not in hs]
    sc = np.array([by_key[k].score for k in keys])
    probs = np.array([by_key[k].payload.get("p_like", np.nan) for k in keys]) if belief_obj is not None else None
    return Output(ranked, head_keys, probs=probs, scores=sc, head_scored=head)


# ---- offline protocol -----------------------------------------------------------------------


def make_ctx(world: World, p, seed: int, events=None) -> Ctx:
    if events is None:
        events, _ = history(world, p, seed)
    now = NOW
    sig = aggregate(events, now=now)
    prof = build_profile(p.name, "video", sig, world.vectors, world.tags, None, catalog_size=len(world.keys), now=now, center=world.center)
    seen = {k for k, s in sig.items() if s.seen or s.in_progress}
    unseen = [k for k in world.keys if k not in seen]
    hist = [k for k in sig if k in world.vectors]
    return Ctx(world, sig, now, unseen, prof, hist, seed)


def fit_platt(scores: np.ndarray, targets: np.ndarray) -> tuple[float, float]:
    """Logistic calibration a*s + b fitted to soft targets (Platt 1999), by Newton steps."""
    s = (scores - scores.mean()) / max(scores.std(), 1e-9)
    mu, sd = scores.mean(), max(scores.std(), 1e-9)
    a, b = 1.0, 0.0
    for _ in range(50):
        p = 1 / (1 + np.exp(-(a * s + b)))
        g = np.array([((p - targets) * s).mean(), (p - targets).mean()])
        h = p * (1 - p)
        H = np.array([[(h * s * s).mean(), (h * s).mean()], [(h * s).mean(), h.mean()]]) + 1e-6 * np.eye(2)
        step = np.linalg.solve(H, g)
        a, b = a - step[0], b - step[1]
        if np.abs(step).max() < 1e-8:
            break
    return a / sd, b - a * mu / sd


def offline(strategies: list[str], seeds: list[int], calib_seeds: list[int], archetypes=ARCHETYPES, world_seed: int = 11) -> dict:
    world = make_world_cached(world_seed)
    # Platt maps for score-only strategies, fitted on separate people.
    platt: dict[str, tuple[float, float]] = {}
    cal_data: dict[str, list] = {s: [] for s in strategies}
    for a in archetypes:
        for sd in calib_seeds:
            p = persona(world, a, sd)
            ctx = make_ctx(world, p, sd)
            q = p_like(world, p, ctx.unseen)
            for s in strategies:
                out = run(s, ctx)
                if out.scores is not None:
                    cal_data[s].append((out.scores, q))
    for s, rows in cal_data.items():
        if rows:
            platt[s] = fit_platt(np.concatenate([r[0] for r in rows]), np.concatenate([r[1] for r in rows]))

    per: dict[str, dict[str, list]] = {s: {} for s in strategies}
    users: list[str] = []
    recommended: dict[str, set] = {s: set() for s in strategies}
    for a in archetypes:
        for sd in seeds:
            p = persona(world, a, sd)
            ctx = make_ctx(world, p, sd)
            users.append(p.name)
            q = p_like(world, p, ctx.unseen)
            truth = dict(zip(ctx.unseen, q))
            uu = utility(world, p, ctx.unseen)
            relevant = {k for k, u in zip(ctx.unseen, uu) if u > LIKE_UTILITY}
            for s in strategies:
                out = run(s, ctx)
                m = per[s]
                rec = out.head
                recommended[s].update(rec)
                vals = {
                    "precision@10": precision_at_k(out.ranked, truth),
                    "recall@10": recall_at_k(out.ranked, relevant),
                    "ndcg@10": ndcg_at_k(out.ranked, truth),
                    "map@10": ap_at_k(out.ranked, relevant),
                    "novelty@10": novelty(rec, ctx.history_keys, world, ctx.profile.baseline),
                    "serendipity@10": serendipity(rec, world, ctx.history_keys, relevant),
                    "ild@10": _ild(rec, world, ctx.profile.baseline),
                }
                probs = out.probs
                if out.scores is not None and s in platt:
                    a_, b_ = platt[s]
                    pp = 1 / (1 + np.exp(-(a_ * out.scores + b_)))
                    vals.update({"brier(platt)": brier(pp, q), "logloss(platt)": log_loss(pp, q), "ece(platt)": ece(pp, q)})
                if probs is not None and not np.isnan(probs).any():
                    vals.update({"brier(raw)": brier(probs, q), "logloss(raw)": log_loss(probs, q), "ece(raw)": ece(probs, q)})
                for k_, v in vals.items():
                    m.setdefault(k_, []).append(v)
                m.setdefault("_archetype", []).append(a)
    for s in strategies:
        per[s]["coverage"] = [len(recommended[s]) / len(world.keys)]
    return {"per": per, "users": users, "platt": platt}


def _ild(rec: list[str], world: World, baseline: float) -> float:
    if len(rec) < 2:
        return 0.0
    V = world.matrix(rec)
    S = normalise_sim(V @ V.T, baseline)
    n = len(rec)
    return float(1.0 - (S.sum() - np.trace(S)) / (n * (n - 1)))


_WORLDS: dict[int, World] = {}


def make_world_cached(seed: int) -> World:
    from .simulation import make_world

    if seed not in _WORLDS:
        _WORLDS[seed] = make_world(seed)
    return _WORLDS[seed]


# ---- online protocol --------------------------------------------------------------------------


def online(strategies: list[str], seeds: list[int], archetypes=ARCHETYPES, rounds: int = 40, explore_ratio: float = 0.125,
           shift_round: int = 20, organic_rate: float = 0.3, world_seed: int = 11, min_utility: float = 0.0) -> dict:
    """Closed loop. Each round = one day: the strategy serves K titles; the person scans them
    (position bias), takes the most appealing if any is appealing enough; life outside Muse
    continues (organic picks with `organic_rate`). At `shift_round` the 'changing' and
    'obsession' people change taste abruptly (a new genre becomes a favourite, the old top
    one is dropped), to measure recovery."""
    world = make_world_cached(world_seed)
    res: dict[str, dict[str, list]] = {s: {} for s in strategies}
    for a in archetypes:
        for sd in seeds:
            base = persona(world, a, sd)
            hist_events, _ = history(world, base, sd)
            for s in strategies:
                p = persona(world, a, sd)  # fresh copy (shifts mutate theta)
                rng = np.random.default_rng(sd * 7 + 1)
                events = list(hist_events)
                hist_keys = sorted({e.key for e in hist_events})
                hist_genres = {world.genre_of[k] for k in hist_keys}
                sat, regret, accepted_u, turnover, disc = [], [], [], [], 0
                prev: list[str] | None = None
                order = np.argsort(-p.theta)
                for r in range(rounds):
                    day = HISTORY_DAYS + r
                    if a in ("changing", "obsession") and r == shift_round:
                        new_g = int(order[-1])
                        p.theta = p.theta.copy()
                        p.theta[int(order[0])] -= 1.8
                        p.theta[new_g] += 2.2
                        if p.theta_end is not None:
                            p.theta_end = p.theta.copy()
                    now = NOW + timedelta(days=r)
                    sig = aggregate(events, now=now)
                    prof = build_profile(p.name, "video", sig, world.vectors, world.tags, None, catalog_size=len(world.keys), now=now, center=world.center)
                    seen = {k for k, x in sig.items() if x.seen or x.in_progress}
                    unseen = [k for k in world.keys if k not in seen]
                    ctx = Ctx(world, sig, now, unseen, prof, list(sig), sd)
                    name, _, xr = s.partition("|x")
                    out = run(name, ctx, explore_ratio=float(xr) if xr else explore_ratio, surface_day=r)
                    shown = out.head
                    q_all = p_like(world, p, unseen, day)
                    q = dict(zip(unseen, q_all))
                    sat.append(float(np.mean([q[k] for k in shown])))
                    regret.append(float(np.sort(q_all)[-K:].mean() - sat[-1]))
                    if prev is not None:
                        turnover.append(1.0 - len(set(prev) & set(shown)) / len(set(prev) | set(shown)))
                    prev = shown
                    pick = respond(world, p, shown, day, rng, min_utility=min_utility)
                    if pick is not None:
                        evs = consume(world, p, pick, day, rng)
                        events += evs
                        u = float(utility(world, p, [pick], day)[0])
                        accepted_u.append(u)
                        if u > LIKE_UTILITY and world.genre_of[pick] not in hist_genres:
                            disc += 1
                    if rng.random() < organic_rate:
                        k = organic_pick(world, p, day, seen | ({pick} if pick else set()), rng)
                        if k:
                            evs = consume(world, p, k, day, rng)
                            events += evs
                m = res[s]
                sat = np.array(sat)
                m.setdefault("satisfaction", []).append(float(sat.mean()))
                m.setdefault("satisfaction first 10", []).append(float(sat[:10].mean()))
                m.setdefault("satisfaction last 10", []).append(float(sat[-10:].mean()))
                m.setdefault("regret", []).append(float(np.mean(regret)))
                m.setdefault("regret first 10", []).append(float(np.mean(regret[:10])))
                m.setdefault("regret last 10", []).append(float(np.mean(regret[-10:])))
                m.setdefault("accept rate", []).append(len(accepted_u) / rounds)
                m.setdefault("accepted utility", []).append(float(np.mean(accepted_u)) if accepted_u else 0.0)
                m.setdefault("liked discoveries", []).append(float(disc))
                m.setdefault("turnover", []).append(float(np.mean(turnover)) if turnover else 0.0)
                if a in ("changing", "obsession"):
                    m.setdefault("recovery (5 rounds after shift)", []).append(float(sat[shift_round:shift_round + 5].mean()))
                    m.setdefault("recovery (rounds 31-40)", []).append(float(sat[-10:].mean()))
                m.setdefault("_archetype", []).append(a)
    return res



# ---- extended closed loop: the next-generation stages, tested against the current system ----
#
# A strategy is "current" plus optional tokens joined with "+":
#   kernel        the previous uncertainty heuristic (before stage 1)
#   personal<l2>  stage 2: per-person ranker refitted weekly on this person's impressions (MAP, prior = shared weights)
#   prov<d>       stage 3: implicit evidence on titles found through Muse gets confidence x d
#   provw<d>      as prov, and the implicit preference x d too
#   ask<r>        stage 3: "good pick?" asked after a recommended title is watched; answered with probability r
#   ids<t>        stage 4: information-directed exploration with threshold t (else the fixed share)
#   x<ratio>      explore dial (default 0.125)
# e.g. "current+personal8+prov0.5+ask0.3+ids0.1"


def parse_spec(spec: str) -> dict:
    out = {"uncertainty": None, "personal": None, "prov": None, "provw": False, "ask": 0.0, "ids": None, "x": 0.125}
    toks = spec.split("+")
    assert toks[0] == "current", spec
    for t in toks[1:]:
        if t == "kernel":
            out["uncertainty"] = "kernel"
        elif t.startswith("personal"):
            out["personal"] = float(t[8:] or 8.0)
        elif t.startswith("provw"):
            out["prov"], out["provw"] = float(t[5:]), True
        elif t.startswith("prov"):
            out["prov"] = float(t[4:])
        elif t.startswith("ask"):
            out["ask"] = float(t[3:])
        elif t.startswith("ids"):
            out["ids"] = float(t[3:])
        elif t.startswith("x"):
            out["x"] = float(t[1:])
        else:
            raise ValueError(t)
    return out


def closed_loop(spec: str, archetype: str, seed: int, rounds: int = 60, shift_round: int = 30, organic_rate: float = 0.3,
                trust_bias: float = 0.0, world_seed: int = 11, refit_every: int = 7) -> dict:
    """One person, one strategy, `rounds` days. Returns per-person metrics. The person's
    responses use the same random stream for every strategy (common random numbers), so
    paired differences between strategies have low variance."""
    from .learn import fit_personal, ips_sample_weight, label_impression
    from .ranking import DEFAULT_WEIGHTS
    from .signals import mark_provenance
    from .simulation import _at

    cfg = parse_spec(spec)
    feats_names = [f for f in DEFAULT_WEIGHTS if f != "mood"]
    world = make_world_cached(world_seed)
    p = persona(world, archetype, seed)
    hist_events, _ = history(world, p, seed)
    rng = np.random.default_rng(seed * 7 + 1)
    ask_rng = np.random.default_rng(seed * 13 + 5)
    events = list(hist_events)
    hist_genres = {world.genre_of[e.key] for e in hist_events}
    shown_at: dict[str, list] = {}
    imps: list[tuple] = []  # (round, key, position, feature vector, shown_at)
    weights = None
    sat, regret, accepted_u, turnover, disc, n_explore, explore_liked, ild, gshare = [], [], [], [], 0, 0, 0, [], []
    prev = None
    order = np.argsort(-p.theta)
    by_key_events: dict[str, list] = {}
    for e in events:
        by_key_events.setdefault(e.key, []).append(e)
    for r in range(rounds):
        day = HISTORY_DAYS + r
        if archetype in ("changing", "obsession") and r == shift_round:
            p.theta = p.theta.copy()
            p.theta[int(order[0])] -= 1.8
            p.theta[int(order[-1])] += 2.2
            if p.theta_end is not None:
                p.theta_end = p.theta.copy()
        now = NOW + timedelta(days=r)
        sig = aggregate(events, now=now)
        if cfg["prov"] is not None:
            mark_provenance(sig, events, shown_at, discount=cfg["prov"], shrink_preference=cfg["provw"])
        prof = build_profile(p.name, "video", sig, world.vectors, world.tags, None, catalog_size=len(world.keys), now=now, center=world.center)
        seen = {k for k, x in sig.items() if x.seen or x.in_progress}
        unseen = [k for k in world.keys if k not in seen]
        if cfg["personal"] is not None and r >= refit_every and r % refit_every == 0:
            rows = [im for im in imps if im[0] <= r - 2]
            if rows:
                X = np.array([im[3] for im in rows])
                y, sw = [], []
                for im in rows:
                    lab, w0 = label_impression(im[4], by_key_events.get(im[1], []))
                    y.append(lab)
                    sw.append(ips_sample_weight(lab, w0, im[2]))
                fit = fit_personal(feats_names, X, np.array(y), np.array(sw), DEFAULT_WEIGHTS, l2=cfg["personal"])
                weights = fit.weights
        ctx = Ctx(world, sig, now, unseen, prof, list(sig), seed)
        out = run("current", ctx, explore_ratio=cfg["x"], surface_day=r, weights=weights, uncertainty=cfg["uncertainty"] or ranking.UNCERTAINTY,
                  explore_mode="ids" if cfg["ids"] is not None else "fixed", ids_threshold=cfg["ids"])
        shown = out.head
        t_show = _at(day) - timedelta(hours=2)
        for j, sc in enumerate(out.head_scored):
            shown_at.setdefault(sc.key, []).append(t_show)
            imps.append((r, sc.key, j, [float(sc.features.get(f, 0.0)) for f in feats_names], t_show))
        q_all = p_like(world, p, unseen, day)
        q = dict(zip(unseen, q_all))
        sat.append(float(np.mean([q[k] for k in shown])))
        regret.append(float(np.sort(q_all)[-K:].mean() - sat[-1]))
        ild.append(intra_list_diversity(out.head_scored, prof.baseline))
        gs = np.bincount([world.genre_of[k] for k in shown], minlength=len(GENRES))
        gshare.append(float(gs.max()) / max(len(shown), 1))
        for sc in out.head_scored:
            if sc.explore:
                n_explore += 1
                explore_liked += q[sc.key]
        if prev is not None:
            turnover.append(1.0 - len(set(prev) & set(shown)) / len(set(prev) | set(shown)))
        prev = shown
        pick = respond(world, p, shown, day, rng)
        new: list = []
        if pick is not None:
            evs = consume(world, p, pick, day, rng, extra_bias=trust_bias)
            new += evs
            u = float(utility(world, p, [pick], day)[0])
            accepted_u.append(u)
            if u > LIKE_UTILITY and world.genre_of[pick] not in hist_genres:
                disc += 1
            rated = any(e.action == "rated" for e in evs)
            if cfg["ask"] and not rated and ask_rng.random() < cfg["ask"]:
                ua = u + float(ask_rng.normal(0, 0.25))
                v = 2 if ua > 1.4 else 1 if ua > LIKE_UTILITY else -1
                new.append(SignalEvent(pick, "movie", "rated", float(v), _at(day) + timedelta(hours=20), "muse", metadata={"value": v}))
        if rng.random() < organic_rate:
            k = organic_pick(world, p, day, seen | ({pick} if pick else set()), rng)
            if k:
                new += consume(world, p, k, day, rng)
        events += new
        for e in new:
            by_key_events.setdefault(e.key, []).append(e)
    sat_a = np.array(sat)
    m = {
        "satisfaction": float(sat_a.mean()),
        "satisfaction last 20": float(sat_a[-20:].mean()),
        "regret": float(np.mean(regret)),
        "accept rate": len(accepted_u) / rounds,
        "accepted utility": float(np.mean(accepted_u)) if accepted_u else 0.0,
        "liked discoveries": float(disc),
        "turnover": float(np.mean(turnover)) if turnover else 0.0,
        "ILD": float(np.mean(ild)),
        "top-genre share": float(np.mean(gshare)),
        "explore slots": float(n_explore) / rounds,
        "explore hit rate": float(explore_liked / n_explore) if n_explore else float("nan"),
    }
    if archetype in ("changing", "obsession"):
        m["recovery (10 days after shift)"] = float(sat_a[shift_round:shift_round + 10].mean())
    return m


def _loop_job(args):
    spec, a, sd, kw = args
    return spec, a, sd, closed_loop(spec, a, sd, **kw)


def online2(strategies: list[str], seeds: list[int], archetypes=ARCHETYPES, workers: int = 6, **kw) -> dict:
    """Runs closed_loop for every (strategy, person) in parallel. Result: {strategy: {metric: [...], "_archetype": [...]}},
    lists aligned across strategies (same order of people), for paired comparisons."""
    import multiprocessing as mp

    people = [(a, sd) for a in archetypes for sd in seeds]
    jobs = [(s, a, sd, kw) for s in strategies for a, sd in people]
    with mp.get_context("fork").Pool(workers) as pool:
        out = pool.map(_loop_job, jobs, chunksize=1)
    got = {(s, a, sd): m for s, a, sd, m in out}
    res: dict[str, dict[str, list]] = {s: {} for s in strategies}
    for s in strategies:
        for a, sd in people:
            for k, v in got[(s, a, sd)].items():
                res[s].setdefault(k, []).append(v)
            res[s].setdefault("_archetype", []).append(a)
            res[s].setdefault("_seed", []).append(sd)
    return res
