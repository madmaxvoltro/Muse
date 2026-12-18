"""The experiment framework (muse_taste.simulation / .lab): metrics are right, the world has
the properties EXPERIMENTS.md relies on, and a tiny run behaves sanely."""

import numpy as np

from muse_taste import lab
from muse_taste.signals import aggregate
from muse_taste.simulation import NOW, history, make_world, p_like, persona


def test_metrics():
    truth = {"a": 0.9, "b": 0.1, "c": 0.5}
    assert lab.precision_at_k(["a", "c"], truth, 2) == 0.7
    assert abs(lab.ndcg_at_k(["a", "c", "b"], truth, 3) - 1.0) < 1e-12
    assert lab.recall_at_k(["a", "b"], {"a", "c"}, 2) == 0.5
    assert lab.ap_at_k(["x", "a"], {"a"}, 2) == 0.5
    p, q = np.array([0.2, 0.8]), np.array([0.2, 0.8])
    assert abs(lab.brier(p, q) - np.mean(q * (1 - q))) < 1e-12  # perfect calibration: only irreducible noise
    assert lab.ece(p, q) == 0.0
    a, b = lab.fit_platt(np.array([-2.0, -1, 0, 1, 2]), np.array([0.1, 0.25, 0.5, 0.75, 0.9]))
    assert a > 0 and abs(b) < 1e-6


def test_world_separates_consumption_from_enjoyment():
    w = make_world()
    p = persona(w, "completionist", 1)
    events, _ = history(w, p, 1)
    sig = aggregate(events, now=NOW)
    completed = [k for k, s in sig.items() if s.completed]
    pl = p_like(w, p, completed)
    assert 0.3 < pl.mean() < 0.9  # finishing is evidence of liking, not proof


def test_tiny_offline_run():
    r = lab.offline(["random", "current"], seeds=[1], calib_seeds=[101], archetypes=("consistent", "overlapping"))
    m = r["per"]
    assert np.mean(m["current"]["ndcg@10"]) > np.mean(m["random"]["ndcg@10"]) + 0.2
    assert "brier(platt)" in m["current"]
