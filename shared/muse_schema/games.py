"""Game metadata as every reader agrees on it (Umbra sends it, the embedding worker, the taste
engine's documents and the recommendation API read it). Pure functions, no dependencies.

Umbra's metadata per game (all optional except title):
  title, genres[], themes[], game_modes[] (single-player / co-op / multiplayer, any common
  spelling), pegi (3/7/12/16/18 or "PEGI 12"), igdb_id, cover_url, summary, keywords[]
  (IGDB keywords), developers[], year
and per event: minutes_played (a `played` session), total_minutes, installed (bool).
"""

from __future__ import annotations

import re
from typing import Any

GAME_MODES = ("single-player", "co-op", "multiplayer")
_MODE_ALIASES = {
    "single": "single-player", "singleplayer": "single-player", "single-player": "single-player", "single player": "single-player",
    "solo": "single-player",
    "coop": "co-op", "co-op": "co-op", "co op": "co-op", "cooperative": "co-op", "co-operative": "co-op", "split screen": "co-op",
    "split-screen": "co-op", "local co-op": "co-op", "online co-op": "co-op",
    "multi": "multiplayer", "multiplayer": "multiplayer", "multi-player": "multiplayer", "pvp": "multiplayer", "online": "multiplayer",
    "mmo": "multiplayer", "massively multiplayer online (mmo)": "multiplayer", "battle royale": "multiplayer",
}
PEGI_AGES = (3, 7, 12, 16, 18)


def _names(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v.get("name") if isinstance(v, dict) else v) for v in value if v]


def game_modes(value: Any) -> list[str]:
    """['Single player', 'Co-operative', 'Split screen'] -> ['single-player', 'co-op']."""
    out: list[str] = []
    for v in _names(value):
        m = _MODE_ALIASES.get(v.strip().lower())
        if m and m not in out:
            out.append(m)
    return out


def pegi_rating(value: Any) -> str | None:
    """12, "12", "PEGI 12", "pegi-16" -> "PEGI 12" (what muse_schema.ratings reads). None for
    anything that isn't a PEGI age."""
    if value in (None, "") or isinstance(value, bool):
        return None
    m = re.search(r"(\d{1,2})", str(value))
    return f"PEGI {int(m.group(1))}" if m and int(m.group(1)) in PEGI_AGES else None


def normalize_game(md: dict) -> dict:
    """IGDB naming -> Muse naming: `summary` is the description, PEGI is the official rating a
    kids profile filters on, modes are the three canonical ones, the IGDB id is a string."""
    md = dict(md or {})
    if md.get("summary") and not md.get("description"):
        md["description"] = md["summary"]
    if md.get("game_modes"):
        md["game_modes"] = game_modes(md["game_modes"])
    if md.get("pegi") not in (None, ""):
        md["pegi"] = pegi_rating(md["pegi"])
        if md["pegi"] and not md.get("official_rating"):
            md["official_rating"] = md["pegi"]
    if md.get("igdb_id") not in (None, ""):
        md["igdb_id"] = str(md["igdb_id"])
    return md
