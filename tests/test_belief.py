"""The GP preference belief (muse_taste.belief): the properties the audit asks for, each
checked directly (docs/research/MATHEMATICAL_AUDIT.md, M3/M4)."""

from __future__ import annotations

import math
from datetime import timedelta

import numpy as np

from muse_taste import belief as bel
from muse_taste.profile import build_profile
from muse_taste.ranking import CandidateInput, score_candidates
from muse_taste.signals import SignalEvent, aggregate
from muse_taste.simulation import NOW, make_world


def _v(*xs, d=8):
    v = np.zeros(d)
    v[: len(xs)] = xs
    return v / np.linalg.norm(v)


def obs(key, vec, value, precision=3.0):
    return bel.Observation(key, vec, value, precision)


def test_no_evidence_means_no_confidence():
    b = bel.Belief([], center=None)
    p = b.predict(np.stack([_v(1), _v(0, 1)]))
    assert np.allclose(p.mean, bel.DEFAULT_HYPER["mean"])
    assert np.allclose(p.std, p.prior_std)
    assert np.allclose(p.n_eff, 0.0)
    # the old kernel-count heuristic reported 0.5 confidence here; the belief reports none
    expected = 0.5 * (1 + math.erf((bel.DEFAULT_HYPER["mean"] - bel.LIKE_THRESHOLD) / p.prior_std[0] / math.sqrt(2)))
    assert abs(p.p_like[0] - expected) < 1e-6


def test_evidence_is_local_and_reduces_uncertainty():
    x, far = _v(1), _v(0, 0, 0, 1)
    b = bel.Belief([obs("a", x, 2.0)], center=np.zeros(8), hyper={"s_lin": 1e-6})
    p = b.predict(np.stack([x, far]))
    assert p.mean[0] > 1.0 and abs(p.mean[1] - bel.DEFAULT_HYPER["mean"]) < 0.05
    assert p.std[0] < 0.6 * p.prior_std[0] and p.std[1] > 0.99 * p.prior_std[1]


def test_reliability_matters():
    """A vague observation (a half-watched film) moves the belief less than a precise one
    (an explicit rating) with the same value."""
    x = _v(1)
    strong = bel.Belief([obs("a", x, 1.5, precision=3.0)], None).predict(x[None])
    weak = bel.Belief([obs("a", x, 1.5, precision=0.3)], None).predict(x[None])
    assert strong.mean[0] > weak.mean[0] and strong.std[0] < weak.std[0]


def test_old_evidence_becomes_uncertain_not_opposite():
    """Decay inflates noise (power prior) instead of shrinking the preference toward zero: an
    old love is still a love, just a less certain one."""
    from muse_taste.signals import ItemSignal

    x = _v(1)
    fresh = ItemSignal("a", "movie", preference=2.0, confidence=3.0, last_ts=NOW, explicit=True, seen=True)
    old = ItemSignal("a", "movie", preference=2.0, confidence=3.0, last_ts=NOW - timedelta(days=1500), explicit=True, seen=True)
    pf = bel.Belief(bel.observations({"a": fresh}, {"a": x}, NOW), None).predict(x[None])
    po = bel.Belief(bel.observations({"a": old}, {"a": x}, NOW), None).predict(x[None])
    assert po.mean[0] > bel.DEFAULT_HYPER["mean"]  # same sign
    assert po.std[0] > pf.std[0]  # less certain
    assert po.mean[0] < pf.mean[0]


def test_duplicated_evidence_is_not_independent_evidence():
    """Ten copies of one observation are ten noisy looks at the *same* point: exactly one
    observation with a tenth of the noise. A kernel *count* would call it ten titles."""
    x, c = _v(1), _v(1, 0.3)
    ten = bel.Belief([obs(f"a{i}", x, 1.0, precision=1.0) for i in range(10)], None).predict(c[None])
    one = bel.Belief([obs("a", x, 1.0, precision=10.0)], None).predict(c[None])
    assert abs(ten.mean[0] - one.mean[0]) < 1e-6 and abs(ten.std[0] - one.std[0]) < 1e-6
    # ...and ten *different* titles near the candidate tell more than ten copies of one
    rng = np.random.default_rng(0)
    spread = [obs(f"b{i}", c + 0.25 * rng.standard_normal(8), 1.0, precision=1.0) for i in range(10)]
    many = bel.Belief(spread, None).predict(c[None])
    assert many.n_eff[0] > ten.n_eff[0]


def test_explicit_negative_beats_many_listens():
    """The brief: a thousand repetitive listening events should not outweigh one explicit
    negative. Per title, signals.py lets the explicit judgement win outright."""
    evs = [SignalEvent("t", "track", "played", 0.3, NOW - timedelta(days=30, minutes=i), "navidrome", progress_pct=100) for i in range(1000)]
    evs.append(SignalEvent("t", "track", "rated", -1.0, NOW - timedelta(days=1), "navidrome", metadata={"value": -1}))
    sig = aggregate(evs, now=NOW)["t"]
    assert sig.preference < 0 and sig.explicit


def test_linear_kernel_transfers_an_attribute_across_genres():
    """Someone who likes the cerebral titles (and dislikes the others) of two genres: in a
    third genre they never touched, the belief ranks its cerebral titles higher. Clusters of
    the liked titles alone can't say anything about an untouched genre."""
    w = make_world(seed=3)
    by_genre: dict[int, list[str]] = {}
    for k in w.keys:
        by_genre.setdefault(w.genre_of[k], []).append(k)
    train = [k for g in (0, 1) for k in by_genre[g]]
    o = [obs(k, w.vectors[k], 1.5 if w.attrs[k][0] > 0.5 else -1.0, 2.0) for k in train if abs(w.attrs[k][0]) > 0.5]
    b = bel.Belief(o, w.center, {"s_loc": 0.3})
    test = by_genre[5]
    p = b.predict(w.matrix(test))
    z = np.array([w.attrs[k][0] for k in test])
    assert np.corrcoef(p.mean, z)[0, 1] > 0.5


def test_calibrate_implicit_shrinks_toward_default():
    from muse_taste.signals import ItemSignal

    sigs = {f"m{i}": ItemSignal(f"m{i}", "movie", preference=-1.5, confidence=3, explicit=True, completed=True, rated=True) for i in range(5)}
    v = bel.calibrate_implicit(sigs)
    assert -1.5 < v < bel.DEFAULT_COMPLETED_PREF
    assert abs(v - (5 * -1.5 + bel.CAL_PRIOR_N * 1.0) / (5 + bel.CAL_PRIOR_N)) < 1e-9
    assert bel.calibrate_implicit({}) == bel.DEFAULT_COMPLETED_PREF
    sigs["s"] = ItemSignal("s", "series", preference=-1.5, confidence=3, explicit=True, completed=True, rated=True)
    assert abs(bel.calibrate_implicit(sigs) - v) < 1e-9  # series aren't on the 1.0 scale


def _profile_world():
    w = make_world(seed=5, per_genre=30)
    keys = [k for k in w.keys if w.genre_of[k] == 0][:12]
    evs = []
    for i, k in enumerate(keys):
        evs.append(SignalEvent(k, "movie", "completed", 1.0, NOW - timedelta(days=10 * i), "jellyfin", progress_pct=100))
    sig = aggregate(evs, now=NOW)
    prof = build_profile("u", "video", sig, w.vectors, w.tags, None, catalog_size=len(w.keys), now=NOW, center=w.center)
    cands = [CandidateInput(key=k, vector=w.vectors[k], tags=w.tags[k]) for k in w.keys if k not in sig]
    return w, prof, cands


def test_scores_are_unchanged_by_the_belief_module():
    """The belief *feature* ships with weight 0 (offline experiments didn't justify more), and
    the belief only replaces the uncertainty: scores, so the exploit part of every list, are
    identical in both uncertainty modes; only sigma/confidence differ."""
    w, prof, cands = _profile_world()
    a = score_candidates(prof, cands, anchor_vectors=w.vectors)
    b = score_candidates(prof, cands, anchor_vectors=w.vectors, uncertainty="kernel")
    assert [round(s.score, 9) for s in a] == [round(s.score, 9) for s in b]
    assert "p_like" in a[0].payload and "p_like" not in b[0].payload
    assert [s.sigma for s in a] != [s.sigma for s in b]


def test_profile_stores_the_belief_state_and_the_request_path_rebuilds_it():
    w, prof, cands = _profile_world()
    assert prof.belief["n_obs"] == 12 and len(prof.belief["center"]) == len(w.center)
    s = score_candidates(prof, cands, anchor_vectors=w.vectors, uncertainty="belief")
    conf = {x.key: x.confidence for x in s}
    near = [c.key for c in cands if w.genre_of[c.key] == 0]
    far = [c.key for c in cands if w.genre_of[c.key] == 4]
    assert np.mean([conf[k] for k in near]) > np.mean([conf[k] for k in far]) + 0.1
    assert all(0.0 <= x.payload["p_like"] <= 1.0 for x in s)
    # an old profile without belief state still works (catalog centre estimated per request)
    prof.belief = {}
    assert score_candidates(prof, cands, anchor_vectors=w.vectors, uncertainty="belief")


def test_fit_hyper_needs_data():
    assert bel.fit_hyper([obs("a", _v(1), 1.0)], None) == bel.DEFAULT_HYPER
