"""Games on the multi-space engine (Umbra, docs/adapters/umbra.md).

Two things make games different from films or music:

* **A person's library is their own.** Umbra reports, per family profile, which games that
  profile can launch (`cataloged`, `metadata.installed` true/false) and which left the library
  (`removed`). Games from a library source (umbra) are only recommended to people whose library
  has them, so a child never sees a game they can't start; `installed=false` asks for "owned but
  not installed" picks.
* **"Because you played X".** The anchors are the games a person played most (or finished or
  favourited) lately; every candidate is explained by the closest one, and each anchor seeds a
  generator of its own so the rows have something to say.

The pure functions take opened event rows (dicts with source, source_item_id, action,
action_weight, timestamp, metadata), so they are unit-testable without a database.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

GAME = "game"
# Sources whose games belong to a person's own library (per-profile ownership).
LIBRARY_SOURCES = ("umbra",)
# How close a candidate must be to an anchor (cosine, text space) to say "Because you played".
BECAUSE_MIN_SIM = 0.35
ANCHORS = 6


@dataclass
class LibraryEntry:
    owned: bool = True
    installed: bool | None = None
    since: datetime | None = None


@dataclass
class Anchor:
    key: str  # "source:source_item_id" (real id)
    title: str
    strength: float
    vector: list[float] | None = None
    last: datetime | None = None


@dataclass
class GameState:
    library: dict[str, LibraryEntry] = field(default_factory=dict)  # key -> entry, every library source
    anchors: list[Anchor] = field(default_factory=list)

    def owned(self, key: str) -> bool:
        e = self.library.get(key)
        return bool(e and e.owned)

    def installed(self, key: str) -> bool | None:
        e = self.library.get(key)
        return e.installed if e else None


def _ts(r: dict) -> Any:
    return r.get("timestamp") or datetime.min


def library_state(rows: Iterable[dict]) -> dict[str, LibraryEntry]:
    """Latest library state per game across a person's ids. `cataloged` puts a game in the
    library (installed or not, from metadata.installed); `removed` takes it out; a `played`
    session proves it was installed then; `metadata.owned: false` on any event also takes it out.
    Later events win."""
    out: dict[str, LibraryEntry] = {}
    for r in sorted(rows, key=_ts):
        if not r.get("source_item_id"):
            continue
        key = f"{r['source']}:{r['source_item_id']}"
        md = r.get("metadata") or {}
        e = out.get(key)
        action = r.get("action")
        if action == "cataloged":
            e = out[key] = LibraryEntry(owned=md.get("owned", True) is not False,
                                        installed=md.get("installed") if isinstance(md.get("installed"), bool) else (e.installed if e else None),
                                        since=_ts(r))
        elif action == "removed":
            out[key] = LibraryEntry(owned=False, installed=False, since=_ts(r))
            continue
        elif action == "played":
            if e is None:
                e = out[key] = LibraryEntry(owned=True, installed=True, since=_ts(r))
            else:
                e.installed = True if md.get("installed") is not False else False
        if e is not None and md.get("owned") is False:
            e.owned = False
        if e is not None and action != "cataloged" and isinstance(md.get("installed"), bool):
            e.installed = md["installed"]
    return out


def play_strength(rows: Iterable[dict], now: datetime, half_life_days: float = 30.0) -> dict[str, tuple[float, str, datetime]]:
    """key -> (strength, title, last positive event): decayed sum of positive weights, so an
    evening with a game last week outweighs an hour a year ago. Negative events subtract."""
    out: dict[str, list] = {}
    for r in rows:
        if not r.get("source_item_id") or r.get("action") in ("cataloged", "removed", "impression"):
            continue
        w = float(r.get("action_weight") or 0.0)
        if w == 0:
            continue
        key = f"{r['source']}:{r['source_item_id']}"
        ts = _ts(r)
        try:
            age = max((now - ts).total_seconds() / 86400.0, 0.0)
        except TypeError:  # naive vs aware timestamps (tests): treat as recent
            age = 0.0
        s = out.setdefault(key, [0.0, "", ts])
        s[0] += w * math.exp(-age * math.log(2) / half_life_days)
        title = (r.get("metadata") or {}).get("title")
        if title:
            s[1] = title
        if w > 0 and ts >= s[2]:
            s[2] = ts
    return {k: (v[0], v[1], v[2]) for k, v in out.items()}


def pick_anchors(strengths: dict[str, tuple[float, str, datetime]], n: int = ANCHORS) -> list[Anchor]:
    """The games a person clearly enjoyed, strongest first (with a title to name them by)."""
    best = sorted(((k, s) for k, s in strengths.items() if s[0] > 0.25), key=lambda kv: -kv[1][0])
    return [Anchor(key=k, title=s[1], strength=s[0], last=s[2]) for k, s in best[:n]]


def _cos(a, b) -> float | None:
    if a is None or b is None:
        return None
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def because(vector: list[float] | None, anchors: list[Anchor], exclude: str | None = None) -> tuple[Anchor, float] | None:
    """The anchor a candidate is closest to, if close enough to say so. Ties go to the stronger
    anchor (a game played for weeks explains better than one tried once)."""
    best: tuple[Anchor, float, float] | None = None  # anchor, similarity, rank score
    for a in anchors:
        if a.key == exclude or not a.title:
            continue
        s = _cos(vector, a.vector)
        if s is None or s < BECAUSE_MIN_SIM:
            continue
        rank = s + 0.02 * min(a.strength, 3.0)
        if best is None or rank > best[2]:
            best = (a, s, rank)
    return (best[0], best[1]) if best else None


def keep(key: str, state: GameState, *, installed: bool | None = None) -> bool:
    """May this game be recommended to this person? Library games only if they own them; with
    `installed` set, only games whose install state matches (unknown counts as installed=None,
    which matches neither filter)."""
    source = key.split(":", 1)[0]
    if source in LIBRARY_SOURCES and not state.owned(key):
        return False
    if installed is not None:
        if source not in LIBRARY_SOURCES:
            return False  # "not installed" only means something for a game you own
        return state.installed(key) is installed
    return True


async def load_state(conn, qd, group: list, *, now: datetime) -> GameState:
    """Library and anchors for a person (all their linked ids)."""
    from muse_schema import content_point_id
    from muse_schema.storage import fetch_open

    lib_rows = await fetch_open(
        conn,
        "SELECT source, source_item_id, action, action_weight, \"timestamp\", metadata FROM event "
        "WHERE user_id = ANY($1::uuid[]) AND item_type = 'game' AND source = ANY($2::text[]) AND source_item_id IS NOT NULL "
        "AND action IN ('cataloged', 'removed', 'played') ORDER BY \"timestamp\"",
        group, list(LIBRARY_SOURCES))
    play_rows = await fetch_open(
        conn,
        "SELECT source, source_item_id, action, action_weight, \"timestamp\", metadata FROM event "
        "WHERE user_id = ANY($1::uuid[]) AND item_type = 'game' AND source_item_id IS NOT NULL "
        "AND action NOT IN ('cataloged', 'impression') AND \"timestamp\" > now() - interval '365 days'",
        group)
    state = GameState(library=library_state(lib_rows), anchors=pick_anchors(play_strength(play_rows, now)))
    if state.anchors:
        ids = [content_point_id(*a.key.split(":", 1)) for a in state.anchors]
        try:
            pts = {str(p.id): p for p in qd.retrieve("content_items", ids, with_vectors=True, with_payload=True)}
        except Exception:
            pts = {}
        for a, pid in zip(state.anchors, ids):
            p = pts.get(pid)
            if p is not None:
                a.vector = list(p.vector)
                a.title = a.title or (p.payload or {}).get("title", "")
    return state
