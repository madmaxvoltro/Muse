"""Stages 2-4 (docs/research/NEXT_GENERATION_ARCHITECTURE.md): per-person ranker, provenance,
"good pick?" questions, information-directed exploration."""

from datetime import datetime, timedelta, timezone

import numpy as np

from muse_taste.learn import fit_personal
from muse_taste.profile import build_profile
from muse_taste.questions import pick_questions
from muse_taste.rerank import info_gain, select
from muse_taste.ranking import Scored
from muse_taste.signals import SignalEvent, aggregate, mark_provenance

NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _ev(key, action, days_ago, **kw):
    return SignalEvent(key, "movie", action, 1.0 if action == "completed" else 0.3, NOW - timedelta(days=days_ago), "jellyfin", **kw)


def test_provenance_marks_only_consumption_soon_after_showing():
    events = [_ev("a", "completed", 5, progress_pct=100), _ev("b", "completed", 5, progress_pct=100), _ev("c", "completed", 5, progress_pct=100)]
    sig = aggregate(events, now=NOW)
    conf_a = sig["a"].confidence
    shown = {"a": [NOW - timedelta(days=6)], "b": [NOW - timedelta(days=20)], "c": [NOW - timedelta(days=4)]}  # c shown *after* watching
    assert mark_provenance(sig, events, shown, discount=0.5) == 1
    assert sig["a"].recommended and not sig["b"].recommended and not sig["c"].recommended
    assert abs(sig["a"].confidence - 0.5 * conf_a) < 1e-9


def test_provenance_never_discounts_explicit_judgements():
    events = [_ev("a", "completed", 5, progress_pct=100), SignalEvent("a", "movie", "rated", -1.0, NOW - timedelta(days=5), "jellyfin", metadata={"value": -1})]
    sig = aggregate(events, now=NOW)
    conf = sig["a"].confidence
    mark_provenance(sig, events, {"a": [NOW - timedelta(days=6)]}, discount=0.5)
    assert sig["a"].recommended and sig["a"].confidence == conf


def test_pick_question_for_unjudged_recommended_titles():
    rng = np.random.default_rng(0)
    vecs = {k: rng.normal(size=8).astype(np.float32) for k in "abcd"}
    events = [_ev(k, "completed", 3, progress_pct=100) for k in "abcd"]
    sig = aggregate(events, now=NOW)
    mark_provenance(sig, events, {"a": [NOW - timedelta(days=4)]})
    prof = build_profile("u", "video", sig, vecs, {}, None, catalog_size=100, now=NOW)
    assert prof.picks_to_rate == ["a"]
    qs = pick_questions(prof, {"a": "Alpha"}, {})
    assert len(qs) == 1 and qs[0].kind == "pick" and "Alpha" in qs[0].payload["prompt"]


def test_personal_ranker_stays_at_shared_weights_without_evidence():
    shared = {"item_sim": 1.0, "quality": 0.3}
    X = np.random.default_rng(1).normal(size=(10, 2))
    fit = fit_personal(["item_sim", "quality"], X, np.zeros(10), np.ones(10), shared)
    assert fit.weights == shared


def test_personal_ranker_learns_a_consistent_personal_signal_but_is_shrunk():
    rng = np.random.default_rng(2)
    n = 400
    X = rng.normal(size=(n, 2))
    # this person picks by "quality", not by similarity
    y = (rng.random(n) < 1 / (1 + np.exp(-(2.0 * X[:, 1] - 1.0)))).astype(float)
    shared = {"item_sim": 1.0, "quality": 0.0}
    loose = fit_personal(["item_sim", "quality"], X, y, np.ones(n), shared, l2=1.0)
    tight = fit_personal(["item_sim", "quality"], X, y, np.ones(n), shared, l2=1000.0)
    assert loose.weights["quality"] > 0.3 and loose.weights["quality"] > tight.weights["quality"]
    assert abs(tight.weights["item_sim"] - 1.0) < 0.1


def _scored(key, score, sigma, v):
    v = v / np.linalg.norm(v)  # embeddings are unit vectors
    return Scored(key, score, sigma, 0.5, {}, {}, None, np.zeros(0), v, None, [], {})


def test_ids_explores_only_when_information_is_cheap():
    rng = np.random.default_rng(3)
    prof = build_profile("u", "video", {}, {}, {}, None, catalog_size=100, now=NOW)
    sure = [_scored(f"s{i}", 1.0 - 0.01 * i, 0.01, rng.normal(size=8)) for i in range(20)]
    # an uncertain candidate scored just below the exploit tail: cheap and informative
    cheap = _scored("u1", 0.80, 0.5, rng.normal(size=8))
    # an uncertain candidate far below: too costly
    costly = _scored("u2", -1.0, 0.5, rng.normal(size=8))
    out = select(sure + [cheap, costly], prof, limit=10, explore_ratio=0.125, explore_mode="ids", ids_threshold=0.1)
    keys = [s.key for s in out]
    assert "u1" in keys and "u2" not in keys and len(keys) == 10
    none = select(sure + [costly], prof, limit=10, explore_ratio=0.125, explore_mode="ids", ids_threshold=0.1)
    assert not any(s.explore for s in none)
    assert info_gain(0.0) == 0.0 and info_gain(0.5) > info_gain(0.1)
