"""Runs next to Muse, not on the download server: S3 inbox -> Mono's library -> Muse's wanted list.

Mono's admin token stays at home this way. Everything from the inbox is checked again, songs
Mono already has are skipped, and the inbox is emptied only after Mono has taken the album."""

from __future__ import annotations

import logging
import tempfile
import time
from pathlib import Path

import httpx

from . import audio
from .clients import Muse, Unavailable
from .config import ImportSettings
from .inbox import BadManifest, Inbox, sha256
from .match import LENGTH_SLACK, norm

log = logging.getLogger("digger.import")


class Mono:
    def __init__(self, url: str, token: str, transport: httpx.BaseTransport | None = None) -> None:
        self.http = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=httpx.Timeout(30, read=300, write=300),
                                 transport=transport)

    def _call(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise Unavailable(f"Mono: {type(e).__name__}") from e
        if r.status_code != 422 and r.status_code >= 400:
            raise Unavailable(f"Mono answered {r.status_code}")
        return r

    def songs(self) -> dict[tuple[str, str], list[float]]:
        out: dict[tuple[str, str], list[float]] = {}
        for t in self._call("GET", "/api/library").json()["tracks"]:
            out.setdefault((norm(t["artist"]), norm(t["title"])), []).append(t["duration"] or 0)
        return out

    def add(self, path: Path, form: dict, cover: Path | None) -> bool:
        """False = Mono can't use this file."""
        with open(path, "rb") as f:
            files = {"file": (path.name, f, "application/octet-stream")}
            if cover:
                files["cover"] = ("cover.jpg", cover.read_bytes(), "image/jpeg")
            r = self._call("POST", "/api/admin/upload", data={k: str(v) for k, v in form.items() if v is not None}, files=files)
        return r.status_code < 400


class Importer:
    def __init__(self, cfg: ImportSettings, inbox: Inbox, mono: Mono, muse: Muse) -> None:
        self.cfg, self.inbox, self.mono, self.muse = cfg, inbox, mono, muse

    def one(self, item_id: str) -> None:
        try:
            m = self.inbox.manifest(item_id)
        except BadManifest as e:
            log.warning("%s: %s; set aside", item_id, e)
            return self.inbox.reject(item_id)
        have = self.mono.songs()
        added = skipped = 0
        with tempfile.TemporaryDirectory(dir=self.cfg.tmp) as tmp:
            cover = Path(tmp) / "cover.jpg" if m["cover"] else None
            if cover:
                self.inbox.fetch(item_id, "cover.jpg", cover)
            for f in m["files"]:
                path = Path(tmp) / f["name"]
                self.inbox.fetch(item_id, f["name"], path)
                length = audio.seconds(path)
                if path.stat().st_size != f["size"] or sha256(path) != f["sha256"] or not length:
                    log.warning("%s: %s is damaged; set aside", item_id, f["name"])
                    return self.inbox.reject(item_id)
                if any(abs(d - length) <= LENGTH_SLACK for d in have.get((norm(f["artist"]), norm(f["title"])), [])):
                    skipped += 1
                elif self.mono.add(path, {"title": f["title"], "artist": f["artist"], "album": m["album"],
                                          "album_artist": m["artist"] if m["album"] else None, "year": m["year"], "track_no": f["no"]},
                                   cover if not added else None):  # one cover per album is enough
                    added += 1
                else:
                    log.warning("%s: Mono can't use %s; set aside", item_id, f["name"])
                    return self.inbox.reject(item_id)
                path.unlink()
        for wid in m["wanted_ids"]:
            self.muse.report(wid, "in_library")
        self.inbox.remove(item_id)
        log.info("%s: %d songs added to Mono, %d were there already", item_id, added, skipped)

    def once(self) -> None:
        for item_id in self.inbox.waiting():
            try:
                self.one(item_id)
            except Unavailable as e:
                log.warning("%s: %s; trying again later", item_id, e)
            except Exception:
                log.exception("%s failed; trying again later", item_id)

    def run(self) -> None:
        log.info("importer started")
        while True:
            try:
                self.once()
            except Unavailable as e:
                log.warning("%s", e)
            time.sleep(self.cfg.interval)
