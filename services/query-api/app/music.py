"""Music beyond the library: the wanted list (for a music-Radarr, Lidarr, webhooks) and new releases."""

from __future__ import annotations

import hmac
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from muse_schema import notify
from muse_schema.config import secret
from pydantic import BaseModel, Field

from .auth import Principal, admin_only, current_principal, principal_for_token, resolve_user, writer
from .db import get_pool

router = APIRouter(tags=["music"])
STATUSES = ("wanted", "grabbed", "in_library", "dismissed", "failed")


def wanted_json(r) -> dict[str, Any]:
    return {
        "id": str(r["id"]), "user_id": str(r["user_id"]) if r["user_id"] else None, "kind": r["kind"],
        "mbid": r["mbid"], "artist_mbid": r["artist_mbid"], "artist": r["artist_name"], "title": r["title"],
        "release_date": r["release_date"].isoformat() if r["release_date"] else None, "reason": r["reason"],
        "score": round(float(r["score"]), 3), "origin": r["origin"], "status": r["status"], "external_id": r["external_id"],
        "created_at": r["created_at"].isoformat(), "updated_at": r["updated_at"].isoformat(),
    }


async def _scope(conn, p: Principal, user: str | None) -> uuid.UUID | None:
    """None = everyone's (admin without user); else one person (their rows + household rows)."""
    if p.admin and user in (None, "", "all"):
        return None
    return await resolve_user(conn, p, user or "me")


async def _list(conn, scope: uuid.UUID | None, status: str | None, kind: str | None, origin: str | None,
                min_score: float, limit: int) -> list[dict]:
    rows = await conn.fetch(
        """
        SELECT * FROM wanted
        WHERE ($1::uuid IS NULL OR user_id = $1 OR user_id IS NULL)
          AND ($2::text IS NULL OR status = $2) AND ($3::text IS NULL OR kind = $3) AND ($4::text IS NULL OR origin = $4)
          AND score >= $5
        ORDER BY score DESC, created_at DESC LIMIT $6
        """,
        scope, status, kind, origin, min_score, limit,
    )
    return [wanted_json(r) for r in rows]


@router.get("/v1/wanted")
async def wanted(
    user: str | None = Query(None, description="'me', a user id, or (admin) omit for the whole household"),
    status: str | None = Query("wanted", description=f"one of {STATUSES}, or omit for all"),
    kind: str | None = Query(None, description="release | recording | artist"),
    origin: str | None = Query(None, description="new_release | discovery | wishlist | assistant | user"),
    min_score: float = Query(0.0, ge=0, le=1),
    limit: int = Query(200, ge=1, le=1000),
    p: Principal = Depends(current_principal),
) -> dict:
    """What should be acquired. A music-Radarr polls this, grabs, and reports back with PUT."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        scope = await _scope(conn, p, user)
        return {"wanted": await _list(conn, scope, status, kind, origin, min_score, limit)}


@router.get("/v1/wanted/lidarr")
async def wanted_lidarr(token: str = Query(..., description="a Muse token (read-only is enough)"),
                        user: str | None = None, min_score: float = 0.5) -> list[dict]:
    """Import-list format for Lidarr-style tools: one entry per artist/album. Lidarr can only
    send a URL, hence the token in the query string — use a read-only token for this."""
    p = await principal_for_token(token)
    pool = await get_pool()
    async with pool.acquire() as conn:
        scope = await _scope(conn, p, user)
        rows = await _list(conn, scope, "wanted", None, None, min_score, 1000)
    out, seen = [], set()
    for w in rows:
        if not w["artist_mbid"]:
            continue
        key = (w["artist_mbid"], w["mbid"] if w["kind"] == "release" else None)
        if key in seen:
            continue
        seen.add(key)
        entry = {"MusicBrainzId": w["artist_mbid"], "ArtistMusicBrainzId": w["artist_mbid"], "ArtistName": w["artist"]}
        if w["kind"] == "release" and w["mbid"]:
            entry.update({"AlbumMusicBrainzId": w["mbid"], "AlbumTitle": w["title"]})
        out.append(entry)
    return out


class WantedIn(BaseModel):
    kind: str = Field("recording", description="release | recording | artist")
    artist: str
    title: str | None = None
    mbid: str | None = None
    artist_mbid: str | None = None
    reason: str | None = None
    score: float = Field(0.7, ge=0, le=1)


@router.post("/v1/users/{user}/wanted")
async def add_wanted(user: str, body: WantedIn, p: Principal = Depends(writer)) -> dict:
    if body.kind not in ("release", "recording", "artist"):
        raise HTTPException(422, "kind must be release, recording or artist")
    pool = await get_pool()
    async with pool.acquire() as conn:
        uid = await resolve_user(conn, p, user)
        origin = "assistant" if p.kind == "user" else "user"
        key = f"manual:{body.kind}:{body.mbid or (body.artist + '|' + (body.title or '')).casefold()}"
        row = await conn.fetchrow(
            "INSERT INTO wanted (user_id, kind, mbid, artist_mbid, artist_name, title, reason, score, origin, dedupe_key) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) ON CONFLICT (user_id, dedupe_key) DO UPDATE SET status = 'wanted', "
            "updated_at = now() RETURNING *",
            uid, body.kind, body.mbid, body.artist_mbid, body.artist, body.title, body.reason, body.score, origin, key,
        )
        await notify.emit(conn, "wanted", {"id": str(row["id"]), "kind": body.kind, "artist": body.artist, "title": body.title,
                                           "mbid": body.mbid, "artist_mbid": body.artist_mbid, "origin": origin}, user_id=uid)
        return wanted_json(row)


class WantedPatch(BaseModel):
    status: str
    external_id: str | None = None


@router.put("/v1/wanted/{wanted_id}")
async def update_wanted(wanted_id: str, body: WantedPatch, p: Principal = Depends(writer)) -> dict:
    """The acquiring tool reports: grabbed / in_library / failed. People can dismiss."""
    if body.status not in STATUSES:
        raise HTTPException(422, f"status must be one of {STATUSES}")
    try:
        wid = uuid.UUID(wanted_id)
    except ValueError:
        raise HTTPException(400, "wanted_id must be a UUID")
    pool = await get_pool()
    async with pool.acquire() as conn:
        owner = await conn.fetchrow("SELECT user_id FROM wanted WHERE id = $1", wid)
        if owner is None:
            raise HTTPException(404, "no such wanted item")
        if not p.admin and p.kind != "adapter":
            mine = await resolve_user(conn, p, "me")
            if owner["user_id"] not in (None, mine):
                raise HTTPException(403, "that wanted item belongs to someone else")
        row = await conn.fetchrow(
            "UPDATE wanted SET status = $2, external_id = COALESCE($3, external_id), updated_at = now() WHERE id = $1 RETURNING *",
            wid, body.status, body.external_id,
        )
        return wanted_json(row)


# --- the digger (services/digger), usually on another machine ---------------------------------------
# Its key opens these three calls and nothing else: no profiles, no history, not even whose wish it is.

DIGGER_KEY = secret("MUSE_DIGGER_KEY", "") or ""
DIGGER_FIELDS = ("id", "kind", "mbid", "artist_mbid", "artist", "title", "release_date", "score", "origin")


async def digger(x_muse_digger_key: str = Header("")) -> None:
    if not DIGGER_KEY or not hmac.compare_digest(x_muse_digger_key.encode(), DIGGER_KEY.encode()):
        raise HTTPException(401, "invalid X-Muse-Digger-Key")


@router.get("/v1/digger/wanted", dependencies=[Depends(digger)])
async def digger_wanted(limit: int = Query(1000, ge=1, le=1000)) -> dict:
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await _list(conn, None, "wanted", None, None, 0.0, limit)
    return {"wanted": [{k: w[k] for k in DIGGER_FIELDS} for w in rows]}


@router.put("/v1/digger/wanted/{wanted_id}", dependencies=[Depends(digger)])
async def digger_report(wanted_id: uuid.UUID, body: WantedPatch) -> dict:
    """grabbed / in_library / failed, or back to wanted. What a person dismissed stays dismissed."""
    if body.status not in ("wanted", "grabbed", "in_library", "failed"):
        raise HTTPException(422, "status must be wanted, grabbed, in_library or failed")
    pool = await get_pool()
    async with pool.acquire() as conn:
        status = await conn.fetchval(
            "UPDATE wanted SET status = CASE WHEN status = 'dismissed' OR (status = 'in_library' AND $2 <> 'in_library') "
            "THEN status ELSE $2 END, external_id = COALESCE($3, external_id), updated_at = now() WHERE id = $1 RETURNING status",
            wanted_id, body.status, body.external_id)
    if status is None:
        raise HTTPException(404, "no such wanted item")
    return {"id": str(wanted_id), "status": status}


class QueueJob(BaseModel):
    id: int
    wanted_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    kind: str = Field(max_length=20)
    artist: str = Field(max_length=300)
    title: str | None = Field(None, max_length=300)
    state: Literal["queued", "downloading", "uploading"]
    size: int = Field(0, ge=0)
    done: int = Field(0, ge=0)
    speed: int | None = Field(None, ge=0)
    note: str | None = Field(None, max_length=300)
    next_try: float | None = None


class QueueIn(BaseModel):
    jobs: list[QueueJob] = Field(max_length=500)
    used_today: int = 0
    daily_limit: int = 0
    blocked: str | None = Field(None, max_length=300)


# The digger sends its whole queue every few seconds, so memory is the right place for it. A removal
# also dismisses the wanted items, which is stored: it still happens when this process restarts.
_queue: QueueIn | None = None
_queue_at = 0.0
_removed: set[int] = set()
QUEUE_FRESH_S = 90


@router.put("/v1/digger/queue", dependencies=[Depends(digger)])
async def digger_queue(body: QueueIn) -> dict:
    """The digger shows what it is doing, and hears which jobs people removed."""
    global _queue, _queue_at
    _queue, _queue_at = body, time.time()
    _removed.intersection_update(j.id for j in body.jobs)
    ids = [w for j in body.jobs for w in j.wanted_ids]
    pool = await get_pool()
    async with pool.acquire() as conn:
        live = {r["id"] for r in await conn.fetch("SELECT id FROM wanted WHERE id = ANY($1::uuid[]) AND status <> 'dismissed'", ids)}
    gone = {j.id for j in body.jobs if j.wanted_ids and not live.intersection(j.wanted_ids)}
    return {"cancel": sorted(_removed | gone)}


@router.get("/v1/downloads", dependencies=[Depends(admin_only)])
async def downloads() -> dict:
    """Everything being fetched or waiting for it: the digger's queue plus wanted items it doesn't have (yet)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM wanted WHERE status IN ('wanted', 'grabbed', 'failed') ORDER BY score DESC, created_at LIMIT 1000")
    online = time.time() - _queue_at < QUEUE_FRESH_S
    items, taken = [], set()
    for j in _queue.jobs if _queue else []:
        taken.update(j.wanted_ids)
        if j.id in _removed:
            continue
        items.append({"id": f"job:{j.id}", "kind": j.kind, "artist": j.artist, "title": j.title, "state": j.state, "size": j.size, "done": j.done,
                      "speed": j.speed if online else None, "note": j.note, "next_try": j.next_try, "removable": True})
    now = datetime.now(timezone.utc)
    for r in rows:
        if r["id"] in taken:
            continue
        # grabbed, but the digger is done with it: it is in the inbox, on its way into the library
        state = {"wanted": "queued", "grabbed": "importing", "failed": "failed"}[r["status"]]
        later = r["release_date"] and r["release_date"] > now.date()
        items.append({"id": f"wanted:{r['id']}", "kind": r["kind"], "artist": r["artist_name"], "title": r["title"], "state": state, "size": 0, "done": 0,
                      "speed": None, "note": f"comes out on {r['release_date'].isoformat()}" if later else None, "next_try": None,
                      "removable": state != "importing" or now - r["updated_at"] > timedelta(days=1)})
    order = {"downloading": 0, "uploading": 1, "importing": 2, "queued": 3, "failed": 4}
    items.sort(key=lambda i: order[i["state"]])  # stable: the digger's own order within each
    return {"digger": {"online": online, "seen_at": _queue_at or None, "used_today": _queue.used_today if _queue else 0,
                       "daily_limit": _queue.daily_limit if _queue else 0, "blocked": _queue.blocked if _queue and online else None},
            "items": items}


@router.delete("/v1/downloads/{item}")
async def remove_download(item: str, p: Principal = Depends(admin_only)) -> dict:
    """Stop it and take it off the list. Muse won't suggest it again; asking for it again still works."""
    if not p.can_write:
        raise HTTPException(403, "this token is read-only")
    what, _, rest = item.partition(":")
    if what == "job":
        job = next((j for j in (_queue.jobs if _queue else []) if str(j.id) == rest), None)
        if not job:
            raise HTTPException(404, "that download is already gone")
        _removed.add(job.id)
        ids = job.wanted_ids
    else:
        try:
            ids = [uuid.UUID(rest)]
        except ValueError:
            raise HTTPException(404, "no such download")
    pool = await get_pool()
    async with pool.acquire() as conn:
        done = await conn.fetch("UPDATE wanted SET status = 'dismissed', updated_at = now() WHERE id = ANY($1::uuid[]) "
                                "AND status IN ('wanted', 'grabbed', 'failed') RETURNING id", ids)
    if what != "job" and not done:
        raise HTTPException(404, "that download is already gone")
    return {"ok": True}


@router.get("/v1/users/{user}/releases")
async def releases(user: str, days: int = Query(90, ge=1, le=730), include_upcoming: bool = True,
                   p: Principal = Depends(current_principal)) -> dict:
    """New (and upcoming) releases by artists this person loves."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        uid = await resolve_user(conn, p, user)
        rows = await conn.fetch(
            """
            SELECT r.*, w.id AS wanted_id, w.status AS wanted_status, w.score
            FROM wanted w JOIN catalog_release r ON r.mbid = w.mbid
            WHERE w.user_id = $1 AND w.origin = 'new_release'
              AND (r.release_date IS NULL OR r.release_date >= current_date - $2::int)
              AND ($3 OR r.release_date IS NULL OR r.release_date <= current_date)
            ORDER BY r.release_date DESC NULLS LAST
            """,
            uid, days, include_upcoming,
        )
    today = date.today()
    return {"releases": [
        {"artist": r["artist_name"], "artist_mbid": r["artist_mbid"], "title": r["title"], "type": r["primary_type"],
         "release_group_mbid": r["mbid"], "release_date": r["release_date"].isoformat() if r["release_date"] else None,
         "upcoming": bool(r["release_date"] and r["release_date"] > today), "wanted_id": str(r["wanted_id"]),
         "status": r["wanted_status"], "affinity": round(float(r["score"]), 3)}
        for r in rows
    ]}


@router.get("/v1/catalog/artists")
async def catalog_artists(followed: bool = True, limit: int = Query(100, ge=1, le=1000),
                          p: Principal = Depends(current_principal)) -> dict:
    """Artists the catalog follows (household favourites) or knows (incl. discovered)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT mbid, name, country, tags, seed_weight, related, fetched_at FROM catalog_artist "
            "WHERE NOT $1 OR seed_weight > 0 ORDER BY seed_weight DESC, name LIMIT $2",
            followed, limit,
        )
    return {"artists": [
        {"mbid": r["mbid"], "name": r["name"], "country": r["country"], "tags": r["tags"], "followed": r["seed_weight"] > 0,
         "related": [{"name": x.get("name"), "mbid": x.get("mbid")} for x in (r["related"] or [])[:10]]}
        for r in rows
    ]}
