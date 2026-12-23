"""Small clients for the services the digger talks to: slskd, Muse, and the public databases
(MusicBrainz for what is on an album, the Cover Art Archive for its cover)."""

from __future__ import annotations

import logging
import ssl
import time
import uuid
from collections import Counter
from typing import Any
from urllib.parse import quote

import httpx

from .config import MuseSettings, env
from .match import norm

log = logging.getLogger("digger.clients")

MB_URL = env("DIGGER_MUSICBRAINZ_URL", "https://musicbrainz.org/ws/2").rstrip("/")
CAA_URL = env("DIGGER_COVERART_URL", "https://coverartarchive.org").rstrip("/")
# MusicBrainz asks for a way to reach you: put an address or URL of your choice in it.
USER_AGENT = env("DIGGER_USER_AGENT", "MuseDigger/1.0")


class Unavailable(RuntimeError):
    """The other side can't be reached or isn't ready. Nothing is wrong with the request."""


# --- slskd --------------------------------------------------------------------------------------


class Slskd:
    """The parts of slskd's REST API (v0, slskd 0.26+) that are needed here."""

    def __init__(self, url: str, key: str, transport: httpx.BaseTransport | None = None) -> None:
        self.http = httpx.Client(base_url=f"{url}/api/v0", headers={"X-API-Key": key}, timeout=30, transport=transport)

    def _call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        for attempt in range(4):
            try:
                r = self.http.request(method, path, **kw)
            except httpx.HTTPError as e:
                raise Unavailable(f"slskd: {type(e).__name__}") from e
            if r.status_code != 429:  # "only one concurrent operation": try again
                break
            time.sleep(1 + attempt)
        if r.status_code in (401, 403):
            raise Unavailable("slskd refused the API key")
        return r

    def ready(self) -> bool:
        return bool(self.state().get("server", {}).get("isLoggedIn"))

    def state(self) -> dict:
        r = self._call("GET", "/application")
        if r.status_code != 200:
            raise Unavailable(f"slskd answered {r.status_code}")
        return r.json()

    def search(self, text: str, seconds: int) -> list[dict]:
        """Search the network; returns the peers' responses. Blocks until the search ends."""
        sid = str(uuid.uuid4())
        r = self._call("POST", "/searches", json={
            "id": sid, "searchText": text, "searchTimeout": seconds * 1000, "responseLimit": 250, "fileLimit": 20000})
        if r.status_code == 409:
            raise Unavailable("slskd isn't logged in to Soulseek")
        if r.status_code != 200:
            raise Unavailable(f"search refused ({r.status_code})")
        # searchTimeout counts from the last response, so a popular search takes longer
        deadline = time.monotonic() + seconds * 4 + 15
        try:
            while time.monotonic() < deadline:
                r = self._call("GET", f"/searches/{sid}")
                if r.status_code == 200 and r.json().get("isComplete"):
                    break
                time.sleep(1)
            r = self._call("GET", f"/searches/{sid}/responses")
            return r.json() if r.status_code == 200 else []
        finally:
            self._call("DELETE", f"/searches/{sid}")

    def enqueue(self, batch_id: str, username: str, files: list[dict]) -> bool:
        """Queue the files as one batch, stored in downloads/<batch_id>/. False = the peer won't."""
        r = self._call("POST", "/transfers/downloads/batches", json={
            "id": batch_id, "username": username, "options": {"destination": batch_id},
            "files": [{"filename": f["filename"], "size": f["size"]} for f in files]}, timeout=90)
        if r.status_code == 201:
            return True
        log.info("peer can't deliver (%s)", r.status_code)
        if r.status_code == 207:  # some were refused: an incomplete album is no use
            self.cancel(username, batch_id)
        return False

    def transfers(self, batch_id: str) -> list[dict] | None:
        r = self._call("GET", f"/transfers/downloads/batches/{batch_id}")
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise Unavailable(f"slskd answered {r.status_code}")
        return r.json().get("transfers") or []

    def cancel(self, username: str, batch_id: str) -> None:
        for t in self.transfers(batch_id) or []:
            path = f"/transfers/downloads/{quote(username, safe='')}/{t['id']}"
            if "Completed" not in str(t.get("state")):
                self._call("DELETE", path)
            self._call("DELETE", path, params={"remove": "true"})


# --- Muse ---------------------------------------------------------------------------------------


class Muse:
    """What the digger's key allows: read the wanted list, report on an item, show the queue."""

    def __init__(self, s: MuseSettings, transport: httpx.BaseTransport | None = None) -> None:
        verify: Any = ssl.create_default_context(cafile=s.ca) if s.ca else True
        self.http = httpx.Client(base_url=s.url, headers={"X-Muse-Digger-Key": s.key}, timeout=30, verify=verify, transport=transport)

    def wanted(self) -> list[dict]:
        try:
            r = self.http.get("/v1/digger/wanted")
        except httpx.HTTPError as e:
            raise Unavailable(f"Muse: {type(e).__name__}: {e}") from e
        if r.status_code != 200:
            raise Unavailable(f"Muse answered {r.status_code}")
        return r.json()["wanted"]

    def report(self, wanted_id: str, status: str, external_id: str | None = None) -> None:
        try:
            r = self.http.put(f"/v1/digger/wanted/{wanted_id}", json={"status": status, "external_id": external_id})
        except httpx.HTTPError as e:
            raise Unavailable(f"Muse: {type(e).__name__}: {e}") from e
        if r.status_code >= 400 and r.status_code != 404:  # 404: the item is gone, nothing to report
            raise Unavailable(f"Muse answered {r.status_code}")


    def queue(self, snapshot: dict) -> list[int]:
        """Show Muse what is going on; returns the jobs someone removed there."""
        try:
            r = self.http.put("/v1/digger/queue", json=snapshot)
        except httpx.HTTPError as e:
            raise Unavailable(f"Muse: {type(e).__name__}: {e}") from e
        if r.status_code == 404:  # a Muse from before the queue page
            return []
        if r.status_code != 200:
            raise Unavailable(f"Muse answered {r.status_code}")
        return [int(i) for i in r.json()["cancel"]]


# --- public databases ---------------------------------------------------------------------------


def _credit(credits: list[dict] | None) -> str:
    return "".join(f"{c.get('name', '')}{c.get('joinphrase', '')}" for c in credits or [])


def _lucene(s: str) -> str:
    return s.replace("\\", " ").replace('"', " ")


class MusicBrainz:
    def __init__(self, proxy: str = "", transport: httpx.BaseTransport | None = None, gap: float = 1.1) -> None:
        self.http = httpx.Client(headers={"User-Agent": USER_AGENT, "Accept": "application/json"}, timeout=30,
                                 follow_redirects=True, proxy=proxy or None, transport=transport)
        self.gap, self.next = gap, 0.0  # 1 request/second is their rule

    def _get(self, path: str, **params: Any) -> dict | None:
        for attempt in range(4):
            time.sleep(max(0.0, self.next - time.monotonic()))
            self.next = time.monotonic() + self.gap
            try:
                r = self.http.get(f"{MB_URL}/{path}", params={**params, "fmt": "json"})
            except httpx.HTTPError as e:
                if attempt == 3:
                    raise Unavailable(f"MusicBrainz: {type(e).__name__}") from e
                time.sleep(self.gap * 2 ** attempt)
                continue
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 404):
                return None
            time.sleep(self.gap * 2 ** (attempt + 1))
        raise Unavailable(f"MusicBrainz answered {r.status_code}")

    def album_of(self, artist: str, title: str, recording_mbid: str | None) -> dict | None:
        """The release group a song belongs to: its studio album, else an EP, else the single."""
        recordings: list[dict] = []
        if recording_mbid:
            hit = self._get(f"recording/{recording_mbid}", inc="releases+release-groups+artist-credits")
            recordings = [hit] if hit else []
        if not recordings:
            data = self._get("recording", query=f'recording:"{_lucene(title)}" AND artist:"{_lucene(artist)}" AND status:official', limit=25)
            recordings = [r for r in (data or {}).get("recordings", []) if int(r.get("score", 0)) >= 90]
        best = None
        for rec in recordings:
            for rel in rec.get("releases") or []:
                g = rel.get("release-group") or {}
                rank = {"Album": 0, "EP": 1, "Single": 2}.get(g.get("primary-type") or "")
                if rank is None or not g.get("id") or g.get("secondary-types"):
                    continue
                if rel.get("status") not in (None, "Official"):
                    continue
                key = (rank, rel.get("date") or g.get("first-release-date") or "9999")
                if best is None or key < best[0]:
                    best = (key, g["id"], g.get("title") or rel.get("title"))
        return {"mbid": best[1], "title": best[2]} if best else None

    def length_of(self, artist: str, title: str) -> int | None:
        """Seconds of the version of a song that is on the most releases; None if unknown."""
        try:
            data = self._get("recording", query=f'recording:"{_lucene(title)}" AND artist:"{_lucene(artist)}" AND status:official', limit=50)
        except Unavailable:  # nice to have: title and artist still have to match
            return None
        same = [r for r in (data or {}).get("recordings", []) if r.get("length") and not r.get("video") and norm(r.get("title")) == norm(title)]
        best = max(same, key=lambda r: len(r.get("releases") or []), default=None)
        return round(best["length"] / 1000) if best else None

    def find_album(self, artist: str, title: str) -> str | None:
        data = self._get("release-group", query=f'releasegroup:"{_lucene(title)}" AND artist:"{_lucene(artist)}"', limit=50)
        hits = [g for g in (data or {}).get("release-groups", []) if norm(g.get("title")) == norm(title)]
        # the album before the single, live set or reissue of the same name; then the original
        hits.sort(key=lambda g: (bool(g.get("secondary-types")), {"Album": 0, "EP": 1}.get(g.get("primary-type") or "", 2),
                                 g.get("first-release-date") or "9999"))
        return hits[0]["id"] if hits else None

    def newest_albums(self, artist_mbid: str, n: int) -> list[dict]:
        data = self._get("release-group", artist=artist_mbid, type="album", limit=100)
        groups = [g for g in (data or {}).get("release-groups", []) if not g.get("secondary-types") and g.get("first-release-date")]
        groups.sort(key=lambda g: g["first-release-date"], reverse=True)
        return [{"mbid": g["id"], "title": g["title"]} for g in groups[:n]]

    def album(self, rg_mbid: str) -> dict | None:
        """{mbid, artist, title, year, tracks: [{title, artist, disc, no, seconds}]} of the most common edition."""
        data = self._get("release", **{"release-group": rg_mbid, "status": "official", "limit": 50,
                                       "inc": "recordings+artist-credits+release-groups"})
        editions = []
        for rel in (data or {}).get("releases", []):
            tracks = []
            for m in rel.get("media") or []:
                if "DVD" in (m.get("format") or "") or "Blu-ray" in (m.get("format") or ""):
                    continue
                for t in m.get("tracks") or []:
                    rec = t.get("recording") or {}
                    if rec.get("video"):
                        continue
                    ms = t.get("length") or rec.get("length")
                    tracks.append({"title": t["title"], "artist": _credit(t.get("artist-credit") or rec.get("artist-credit")),
                                   "disc": m.get("position") or 1, "no": t.get("position") or len(tracks) + 1,
                                   "seconds": round(ms / 1000) if ms else None})
            if tracks:
                editions.append((rel, tracks))
        if not editions:
            return None
        counts = Counter(len(t) for _, t in editions)
        size = min(counts, key=lambda n: (-counts[n], n))
        rel, tracks = min((e for e in editions if len(e[1]) == size),
                          key=lambda e: (any(t["seconds"] is None for t in e[1]), e[0].get("date") or "9999"))
        group = rel.get("release-group") or {}
        date = group.get("first-release-date") or rel.get("date") or ""
        artist = _credit(rel.get("artist-credit"))
        for t in tracks:
            t["artist"] = t["artist"] or artist
        return {"mbid": rg_mbid, "artist": artist, "title": group.get("title") or rel["title"],
                "year": int(date[:4]) if date[:4].isdigit() else None, "tracks": tracks}

    def cover(self, rg_mbid: str) -> bytes | None:
        try:
            r = self.http.get(f"{CAA_URL}/release-group/{rg_mbid}/front-1200")
        except httpx.HTTPError:
            return None
        ok = r.status_code == 200 and r.headers.get("content-type", "").startswith("image/") and len(r.content) < 20_000_000
        return r.content if ok else None
