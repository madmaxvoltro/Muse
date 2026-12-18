"""Regression tests for the engineering audit's fixes (docs/research/ENGINEERING_AUDIT.md)."""

from __future__ import annotations

from datetime import timedelta

import numpy as np

from muse_taste.learn import fit_weights
from muse_taste.profile import Anchor, Prototype
from muse_taste.ranking import DEFAULT_WEIGHTS
from muse_taste.signals import ItemSignal
from muse_taste.simulation import NOW

from test_flow import services


def _engine():
    services()
    import sys

    return sys.modules["recapi.engine"] if "recapi.engine" in sys.modules else __import__("recapi.engine", fromlist=["x"])


def _profile():
    from muse_taste.profile import TasteProfile

    return TasteProfile(
        user_id="u", domain="video", computed_at=NOW.isoformat(), baseline=0.2, interests=[],
        negatives=[Prototype("bad", [1.0, 0.0], 1.0)], short_term=None, tag_weights={}, tag_scale=1.0,
        anchors=[Anchor("good", 1.0, 2.0, 1.0), Anchor("bad", -1.5, 3.0, -1.5)], seen=["good", "bad"], in_progress=[],
        backlog={}, abandoned=[], n_positive=1, n_negative=1, total_confidence=5.0,
    )


def sig(key, pref, explicit=True):
    return ItemSignal(key, "movie", preference=pref, confidence=3.0, last_ts=NOW, explicit=explicit, seen=True)


def test_fold_recent_replaces_contradicted_judgements():
    """E4: a thumbs-down on a loved title removes its positive anchor; a new love for a
    disliked title removes its repulsor. Before, both stayed and fought each other."""
    eng = _engine()
    prof = _profile()
    neg, pos = eng.fold_recent(prof, {"good": sig("good", -1.5), "bad": sig("bad", 2.0)})
    assert [k for k, _ in neg] == ["good"] and [k for k, _ in pos] == ["bad"]
    assert all(not (a.key == "good" and a.preference > 0) for a in prof.anchors)
    assert all(not (a.key == "bad" and a.preference < 0) for a in prof.anchors)
    assert not any(p.key == "bad" for p in prof.negatives)


def test_fold_recent_is_idempotent_over_the_snapshot_overlap():
    """E2: the profile snapshot overlaps the recent window by the ingest lag; an event already
    in the profile must not be added a second time."""
    eng = _engine()
    prof = _profile()
    neg, pos = eng.fold_recent(prof, {"good": sig("good", 1.0, explicit=False), "bad": sig("bad", -1.5)})
    assert neg == [] and pos == []
    assert "x" not in prof.seen
    eng.fold_recent(prof, {"x": sig("x", 1.0)})
    assert "x" in prof.seen


def test_ranker_refit_does_not_adopt_noise():
    """E7: features unrelated to the label must not be adopted just because the held-out AUC
    happens to be 0.01 higher."""
    names = list(DEFAULT_WEIGHTS)
    adopted = 0
    for seed in range(8):
        rng = np.random.default_rng(seed)
        n = 400
        X = rng.standard_normal((n, len(names))) * 0.3
        y = (rng.random(n) < 0.3).astype(float)
        res = fit_weights(names, X, y, np.ones(n), np.arange(n), DEFAULT_WEIGHTS)
        adopted += res.adopted
    assert adopted <= 1


def test_ranker_refit_still_adopts_real_signal():
    names = list(DEFAULT_WEIGHTS)
    rng = np.random.default_rng(1)
    n = 2000
    X = rng.standard_normal((n, len(names))) * 0.3
    q = names.index("quality")
    y = (rng.random(n) < 1 / (1 + np.exp(-(4 * X[:, q] - 1)))).astype(float)
    res = fit_weights(names, X, y, np.ones(n), np.arange(n), DEFAULT_WEIGHTS)
    assert res.adopted
