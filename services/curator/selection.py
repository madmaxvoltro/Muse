"""What the curator may add, before taste decides which: never something the household already
has, nothing that isn't out yet, and a film franchise from its first part, one part at a time.

All keys here are blind canonical keys (scoring.canon_for / muse_taste.store.blind_canon).
"""

from __future__ import annotations

import logging
from datetime import date

import httpx
from qdrant_client import QdrantClient, models as qm
from muse_taste.store import ITEMS_COLLECTION, blind_canon, open_payload

from arr_client import list_items
from muse_taste.ranking import CandidateInput
from scoring import canon_for

logger = logging.getLogger("muse.curator.selection")


async def owned_keys(qdrant: QdrantClient, arr_client, arr_config) -> set[str]:
    """Everything the household has: titles in Jellyfin (available in the vector store) and
    everything Radarr/Sonarr know about, downloaded or still wanted."""
    keys: set[str] = set()
    offset = None
    while True:
        pts, offset = qdrant.scroll(ITEMS_COLLECTION, limit=500, offset=offset, with_payload=True,
                                    scroll_filter=qm.Filter(must=[qm.FieldCondition(key="available", match=qm.MatchValue(value=True))]))
        for p in pts:
            pl = open_payload(p.payload)
            if pl.get("canon_key"):
                keys.add(pl["canon_key"])
        if offset is None:
            break
    if arr_client is not None and arr_config is not None:
        for item_type in ("movie", "series_episode"):
            if not arr_config.enabled(item_type):
                continue
            try:
                for it in await list_items(arr_client, arr_config, item_type):
                    if it.tmdb_id:
                        keys.add(canon_for(item_type, str(it.tmdb_id)))
            except (httpx.HTTPError, RuntimeError):
                logger.warning("could not list %s from arr; ownership from Jellyfin only", item_type)
    return keys


def released(c: CandidateInput, today: date | None = None) -> bool:
    """Out already: has votes (TMDB has 0 for unreleased titles) and isn't from a future year."""
    today = today or date.today()
    if c.vote_count is not None and c.vote_count == 0:
        return False
    year = c.payload.get("year")
    return not (isinstance(year, int) and year > today.year)


async def collection_of(tmdb, c: CandidateInput) -> int | None:
    """A film's franchise (TMDB collection) id, from the candidate or TMDB (cached)."""
    if c.payload.get("collection_id"):
        return int(c.payload["collection_id"])
    real = str(c.payload.get("real_key") or "")
    if tmdb is None or not real.startswith("tmdb:movie:"):
        return None
    d = await tmdb.details("movie", int(real.rsplit(":", 1)[1]))
    coll = (d or {}).get("collection") or {}
    return int(coll["id"]) if coll.get("id") else None


def next_part(parts: list[dict], owned: set[str], seen: set[str], managed: set[str], today: date | None = None) -> dict | None:
    """The franchise part to add: the first released part nobody has seen. None when an earlier
    part is still waiting to be watched (owned or added by the curator but unseen): one part at
    a time, in order."""
    today_s = (today or date.today()).isoformat()
    for p in parts:
        if not p.get("release_date") or p["release_date"] > today_s or not p.get("vote_count"):
            continue  # not out yet
        key = blind_canon(f"tmdb:movie:{p['tmdb_id']}")
        if key in seen:
            continue
        if key in owned or key in managed:
            return None  # the household has this part and hasn't watched it: wait
        return p
    return None


def as_candidate(part: dict, like: CandidateInput, collection_id: int) -> CandidateInput:
    """The franchise part in place of the candidate that drew it in (it keeps that score)."""
    real = f"tmdb:movie:{part['tmdb_id']}"
    return CandidateInput(key=blind_canon(real), vector=like.vector, tags=like.tags, vote_average=like.vote_average, vote_count=part.get("vote_count"),
                          payload={"title": part.get("title"), "year": part.get("year"), "collection_id": collection_id, "real_key": real,
                                   "drawn_by": like.payload.get("title")})
