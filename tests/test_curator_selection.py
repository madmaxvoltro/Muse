"""What the curator may add: nothing owned, nothing unreleased, franchises from the first part."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT / "services" / "curator"))

from muse_taste.ranking import CandidateInput  # noqa: E402
from muse_taste.store import blind_canon  # noqa: E402
from selection import as_candidate, next_part, released  # noqa: E402

TODAY = date(2026, 12, 18)
LOTR = [  # TMDB collection parts, in release order
    {"tmdb_id": 120, "title": "The Fellowship of the Ring", "year": 2001, "release_date": "2001-12-18", "vote_count": 27000},
    {"tmdb_id": 121, "title": "The Two Towers", "year": 2002, "release_date": "2002-12-18", "vote_count": 23000},
    {"tmdb_id": 122, "title": "The Return of the King", "year": 2003, "release_date": "2003-12-17", "vote_count": 25000},
]


def key(tmdb_id: int) -> str:
    return blind_canon(f"tmdb:movie:{tmdb_id}")


def cand(year=2003, votes=100) -> CandidateInput:
    return CandidateInput(key=key(122), vector=np.ones(4, np.float32), tags=["fantasy"], vote_average=8.5, vote_count=votes,
                          payload={"title": "The Return of the King", "year": year, "real_key": "tmdb:movie:122"})


def test_a_franchise_starts_at_its_first_part():
    assert next_part(LOTR, owned=set(), seen=set(), managed=set(), today=TODAY)["tmdb_id"] == 120


def test_it_continues_after_what_was_watched():
    assert next_part(LOTR, owned={key(120)}, seen={key(120)}, managed=set(), today=TODAY)["tmdb_id"] == 121


def test_one_part_at_a_time():
    # part 1 is in the library (or the curator added it) but nobody watched it yet: wait
    assert next_part(LOTR, owned={key(120)}, seen=set(), managed=set(), today=TODAY) is None
    assert next_part(LOTR, owned=set(), seen=set(), managed={key(120)}, today=TODAY) is None


def test_whole_franchise_seen_gives_nothing():
    assert next_part(LOTR, owned=set(), seen={key(120), key(121), key(122)}, managed=set(), today=TODAY) is None


def test_unreleased_parts_are_skipped():
    parts = [{"tmdb_id": 9, "title": "Part Two", "year": 2027, "release_date": "2027-05-01", "vote_count": 0}]
    assert next_part(parts, owned=set(), seen=set(), managed=set(), today=TODAY) is None


def test_substitute_keeps_the_score_inputs_and_says_why():
    c = as_candidate(LOTR[0], cand(), 119)
    assert c.key == key(120) and c.payload["real_key"] == "tmdb:movie:120"
    assert c.payload["drawn_by"] == "The Return of the King" and c.vote_average == 8.5


def test_released():
    assert released(cand(), TODAY)
    assert not released(cand(votes=0), TODAY)  # TMDB: no votes = not out yet
    assert not released(cand(year=2027), TODAY)
    assert released(cand(votes=None), TODAY)  # unknown vote count: don't guess
