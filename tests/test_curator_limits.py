"""The household's daily title limit and the assumed sizes the admin sets for the curator."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT / "services" / "curator"))

from budget import GB, adds_left_today, estimated_bytes  # noqa: E402


def test_no_household_limit_means_none():
    assert adds_left_today({"daily_titles": None}, 7) is None


def test_limit_counts_down_and_never_goes_negative():
    assert adds_left_today({"daily_titles": 1}, 0) == 1
    assert adds_left_today({"daily_titles": 1}, 1) == 0
    assert adds_left_today({"daily_titles": 1}, 3) == 0  # lowered after adds: stop, don't go below zero
    assert adds_left_today({"daily_titles": 0}, 0) == 0  # 0 stops adding


def test_estimates_follow_settings():
    s = {"movie_gb": 60, "season_gb": 15}
    assert estimated_bytes(s, "movie") == 60 * GB
    assert estimated_bytes(s, "series_episode") == 15 * GB
