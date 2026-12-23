"""The download server's loop: wanted list -> what is it exactly -> who has it -> download within
the daily limit -> check -> tag -> S3 inbox -> tell Muse."""

from __future__ import annotations

import logging
import shutil
import time
import uuid
from datetime import date
from pathlib import Path

from . import audio, match
from .clients import Muse, MusicBrainz, Slskd, Unavailable
from .config import RunSettings
from .inbox import Inbox, sha256
from .store import Store

log = logging.getLogger("digger")

HOUR = 3600
RETRY_AFTER = [6 * HOUR, 24 * HOUR, 72 * HOUR, 168 * HOUR, 168 * HOUR]  # then it's reported as failed
KEEP_CANDIDATES = 6
ARTIST_ALBUMS = 3  # someone asked for an artist: their newest albums
ASKED = {"user", "assistant", "wishlist"}  # a person wanted this; it goes before Muse's own ideas
WHOLE_ALBUM = {"discovery", "user", "assistant"}  # a song from these brings its album; a wishlist can be hundreds of loose songs
ASK_AGAIN_AFTER = 6 * HOUR
WANTED_LIMIT = 1000  # what Muse returns at most
QUEUE_SHOWN = 500
ONLY_THE_SONG = "nobody has the whole album, looking for the song"


class Worker:
    def __init__(self, cfg: RunSettings, store: Store, slskd: Slskd, muse: Muse, mb: MusicBrainz, inbox: Inbox) -> None:
        self.cfg, self.store, self.slskd, self.muse, self.mb, self.inbox = cfg, store, slskd, muse, mb, inbox
        self.last_sync = self.last_search = float("-inf")
        self.blocked: str | None = None
        self.measured: dict[int, tuple[float, int]] = {}  # job -> when, bytes: for its speed

    # --- the wanted list ---

    def sync(self) -> None:
        items = self.muse.wanted()
        listed = {w["id"] for w in items}
        pending = {r["wanted_id"] for r in self.store.reports()}  # Muse hasn't heard about these yet
        for w in items:
            if w["score"] < self.cfg.min_score and w["origin"] not in ASKED:
                continue
            if w.get("release_date") and date.fromisoformat(w["release_date"]) > date.today():
                continue  # not out yet
            if not w.get("title") and w["kind"] != "artist":
                continue
            job = self.store.by_wanted(w["id"])
            if job and job["state"] == "failed":  # asked for again after we gave up
                self.store.update(job, state="queued", attempts=0, next_try=0, note=None)
            if job and job["state"] == "done" and w["id"] not in pending and time.time() - job["updated"] > ASK_AGAIN_AFTER:
                self.store.update(job, state="queued", attempts=0, next_try=0, album=None)  # asked for again later on
            if job:
                continue
            key = f"{w['kind']}:{w['mbid'] or match.norm(w['artist']) + '|' + match.norm(w['title'])}"
            job = self.store.by_key(key) or self.store.add(
                key=key, kind=w["kind"], artist=w["artist"], title=w["title"], mbid=w["mbid"], artist_mbid=w["artist_mbid"],
                origin=w["origin"], priority=w["score"] + (1 if w["origin"] in ASKED else 0))
            self._join(w["id"], job)
        if len(items) < WANTED_LIMIT:  # the whole list: what isn't on it any more was dismissed or found elsewhere
            for job in self.store.jobs("queued"):
                ids = self.store.wanted_ids(job["id"])
                for wid in ids:
                    if wid not in listed and wid not in pending:
                        self.store.unlink(wid)
                if ids and not self.store.wanted_ids(job["id"]):
                    self.store.delete(job["id"])

    def _join(self, wanted_id: str, job: dict) -> None:
        self.store.link(wanted_id, job["id"])
        if job["state"] == "failed":
            self.store.update(job, state="queued", attempts=0, next_try=0, note=None)
        elif job["state"] != "queued":
            self.store.report(job, "grabbed")

    def flush_reports(self) -> None:
        for r in self.store.reports():
            self.muse.report(r["wanted_id"], r["status"], r["external_id"])
            self.store.reported(r)

    # --- what exactly ---

    def resolve(self, job: dict) -> dict | None:
        """Fill in job.album from MusicBrainz. Returns the job to go on with, or None when it turned
        into (or was merged with) others, or can't be found."""
        if job["album"]:
            return job
        if job["kind"] == "artist":
            albums = self.mb.newest_albums(job["artist_mbid"] or job["mbid"], ARTIST_ALBUMS) if job["artist_mbid"] or job["mbid"] else []
            if not albums:
                self.retry_later(job, "no albums known for this artist")
                return None
            for a in albums[1:]:  # extra albums ride along; the wanted item follows the newest one
                if not self.store.by_key(f"release:{a['mbid']}"):
                    self.store.add(key=f"release:{a['mbid']}", kind="release", artist=job["artist"], title=a["title"], mbid=a["mbid"],
                                   origin=job["origin"], priority=job["priority"])
            return self._as_album(job, albums[0]["mbid"], albums[0]["title"])
        if job["kind"] == "recording":
            whole = self.cfg.discovery == "album" and job["origin"] in WHOLE_ALBUM and not job["note"] == ONLY_THE_SONG
            found = self.mb.album_of(job["artist"], job["title"], job["mbid"]) if whole else None
            if found:
                song = {"key": job["key"], "title": job["title"], "mbid": job["mbid"]}
                album_job = self._as_album(job, found["mbid"], found["title"])
                if album_job and job["origin"] in ASKED:
                    self.store.update(job, album={**job["album"], "song": song})
                return album_job
            self.store.update(job, album={"mbid": None, "artist": job["artist"], "title": None, "year": None, "tracks": [
                {"title": job["title"], "artist": job["artist"], "disc": None, "no": None,
                 "seconds": self.mb.length_of(job["artist"], job["title"])}]})
            return job
        mbid = job["mbid"] or self.mb.find_album(job["artist"], job["title"])
        if not mbid:
            self.retry_later(job, "not in MusicBrainz")
            return None
        return self._as_album(job, mbid, job["title"])

    def _as_album(self, job: dict, mbid: str, title: str) -> dict | None:
        other = self.store.by_key(f"release:{mbid}")
        if other and other["id"] != job["id"]:  # two people, or two songs of one album: one download
            ids = self.store.wanted_ids(job["id"])
            self.store.delete(job["id"])
            for wid in ids:
                self._join(wid, other)
            return None
        album = self.mb.album(mbid)
        self.store.update(job, key=f"release:{mbid}", kind="release", mbid=mbid, title=title)
        if not album:
            self.retry_later(job, "no track list in MusicBrainz yet")
            return None
        self.store.update(job, album=album)
        return job

    # --- who has it ---

    def find(self, job: dict) -> list[dict]:
        album, first = job["album"], job["album"]["tracks"][0]
        whole = job["kind"] == "release"
        artist = "" if match.norm(album["artist"]) == "variousartists" else album["artist"]
        texts = [match.query(artist, album["title"])] if whole else [match.query(first["artist"], first["title"])]
        if whole:  # "Album (Deluxe Edition)" is often filed under "Album"
            texts.append(match.query(artist, album["title"].split("(")[0].split("[")[0]))
        limit = min(x for x in (self.cfg.max_album_bytes, self.cfg.daily_bytes) if x)
        rank = match.rank_albums if whole else match.rank_tracks
        lossy = self.cfg.allow_lossy and job["attempts"] >= self.cfg.lossless_tries
        for text in dict.fromkeys(t for t in texts if t):
            time.sleep(max(0.0, self.last_search + self.cfg.search_gap - time.monotonic()))  # the network bans fast searchers
            self.last_search = time.monotonic()
            responses = self.slskd.search(text, self.cfg.search_seconds)
            found = rank(responses, album, allow_lossy=lossy, max_bytes=limit)
            log.info("job %s: %d peers answered, %d have it", job["id"], len(responses), len(found))
            if found:
                log.info("job %s: best is %s %s-bit %s Hz, %s kbps", job["id"], *found[0]["format"], found[0]["kbps"])
                peers: dict[str, dict] = {}
                for c in found:  # a peer that fails once will fail with its second folder too
                    peers.setdefault(c["username"], c)
                return list(peers.values())[:KEEP_CANDIDATES]
        return []

    # --- limits ---

    def why_not(self, size: int) -> str | None:
        used, reserved = self.store.used_today(), self.store.reserved()
        if used + reserved + size > self.cfg.daily_bytes:
            return "daily limit reached"
        if self.cfg.total_bytes and self.store.kept() + size > self.cfg.total_bytes:
            return "total limit reached"
        if shutil.disk_usage(self.cfg.downloads).free - reserved - size < self.cfg.min_free_bytes:
            return "not enough free disk space"
        return None

    # --- downloading ---

    def start_next(self) -> bool:
        job = self.store.next_queued(time.time())
        if not job or len(self.store.jobs("downloading")) >= self.cfg.parallel:
            return False
        if (reason := self.why_not(0)) or self.store.used_today() + self.store.reserved() >= self.cfg.daily_bytes * 0.99:
            self._say(reason or "daily limit reached")
            return False
        job = self.resolve(job)
        if not job:
            return True
        candidates = job["candidates"] or self.find(job)
        if not candidates:
            if not self._only_the_song(job):
                self.retry_later(job, "nobody online has it complete")
            return True
        self.store.update(job, candidates=candidates)
        self.try_candidate(job)
        return True

    def _only_the_song(self, job: dict) -> bool:
        """Someone asked for a song and its album isn't to be had, twice: then at least the song."""
        song = job["album"].get("song")
        if not song or job["attempts"] < 1 or len(self.store.wanted_ids(job["id"])) != 1 or self.store.by_key(song["key"]):
            return False
        log.info("job %s: nobody has the whole album, looking for the song", job["id"])
        self.store.update(job, kind="recording", key=song["key"], title=song["title"], mbid=song["mbid"], album=None, next_try=0, note=ONLY_THE_SONG)
        return True

    def _say(self, reason: str | None) -> None:
        if reason and reason != self.blocked:
            log.info("waiting: %s", reason)
        self.blocked = reason

    def try_candidate(self, job: dict) -> None:
        """Start with the best remaining peer; when none is left, try again another day."""
        while job["candidates"]:
            c = job["candidates"][0]
            if reason := self.why_not(c["size"]):
                self._say(reason)
                # keeps its candidates and its attempt; peers may be gone in an hour, then it searches again
                self.store.update(job, state="queued", batch=None, seen={}, size=0, next_try=time.time() + HOUR, note=reason)
                return
            self._say(None)
            batch = str(uuid.uuid4())
            # stored before asking, so a crash in between can't lose track of a running download
            self.store.update(job, state="downloading", batch=batch, seen={}, size=c["size"], trouble=0, progress_at=time.time(), note=None)
            if self.slskd.enqueue(batch, c["username"], c["files"]):
                log.info("job %s: downloading %d files, %.0f MB", job["id"], len(c["files"]), c["size"] / 1e6)
                self.store.report(job, "grabbed")
                return
            self.store.update(job, candidates=job["candidates"][1:])
        self.retry_later(job, "no peer could deliver it")

    def advance(self, job: dict) -> None:
        transfers = self.slskd.transfers(job["batch"])
        if not transfers:
            return self.next_peer(job, "slskd lost the download")
        self._count(job, transfers)
        states = [str(t.get("state")) for t in transfers]
        if all("Succeeded" in s for s in states):
            self.store.update(job, state="uploading", next_try=0)
            return self.finish(job)
        # slskd retries by itself and shows a failure for a moment in between: believe it the third time
        failed = any("Completed" in s and "Succeeded" not in s for s in states)
        self.store.update(job, trouble=job["trouble"] + 1 if failed else 0)
        if job["trouble"] >= 3:
            return self.next_peer(job, "a transfer failed")
        if time.time() - job["progress_at"] > self.cfg.stall_seconds:
            return self.next_peer(job, "no progress")

    def _count(self, job: dict, transfers: list[dict]) -> None:
        seen = dict(job["seen"])
        new = 0
        for t in transfers:
            now, before = int(t.get("bytesTransferred") or 0), seen.get(t["id"], 0)
            new += now - before if now >= before else now  # smaller: it started over
            seen[t["id"]] = now
        if new:
            self.store.add_traffic(new)
            self.store.update(job, seen=seen, progress_at=time.time())

    def next_peer(self, job: dict, why: str) -> None:
        log.info("job %s: %s, trying the next peer", job["id"], why)
        try:
            self.slskd.cancel(job["candidates"][0]["username"], job["batch"])
        finally:
            self._clean(job)
        self.store.update(job, candidates=job["candidates"][1:], batch=None)
        self.try_candidate(job)

    def _clean(self, job: dict) -> None:
        if job["batch"]:
            shutil.rmtree(self.cfg.downloads / job["batch"], ignore_errors=True)

    def retry_later(self, job: dict, why: str) -> None:
        n = job["attempts"]
        gone = n >= len(RETRY_AFTER)
        log.info("job %s: %s%s", job["id"], why, ", giving up" if gone else "")
        self.store.update(job, state="failed" if gone else "queued", attempts=n + 1, batch=None, candidates=[], seen={}, size=0,
                          next_try=0 if gone else time.time() + RETRY_AFTER[n], note=why)
        self.store.report(job, "failed" if gone else "wanted")

    # --- finished ---

    def _collect(self, job: dict) -> dict[str, Path] | None:
        """Pair what was downloaded with the track list, by the size the peer promised, and check it."""
        folder = self.cfg.downloads / job["batch"]
        on_disk = [p for p in sorted(folder.rglob("*")) if p.is_file() and not p.is_symlink()]
        out: dict[str, Path] = {}
        for i, (track, f) in enumerate(zip(job["album"]["tracks"], job["candidates"][0]["files"]), 1):
            name = match.split_path(f["filename"])[1]
            fits = [p for p in on_disk if p.stat().st_size == f["size"] and p.suffix.lower() == Path(name).suffix.lower()]
            fits.sort(key=lambda p: match.norm(p.stem) != match.norm(Path(name).stem))
            path = next((p for p in fits if self._sounds_right(p, track)), None)
            if not path:
                log.info("job %s: file %d isn't what was promised", job["id"], i)
                return None
            on_disk.remove(path)
            out[f"{track['disc'] or 1:02d}-{track['no'] or i:02d}{path.suffix.lower()}"] = path
        return out if len(out) == len(job["album"]["tracks"]) else None

    @staticmethod
    def _sounds_right(path: Path, track: dict) -> bool:
        length = audio.seconds(path)
        return length is not None and (not track["seconds"] or abs(length - track["seconds"]) <= match.LENGTH_SLACK)

    def finish(self, job: dict) -> None:
        album = job["album"]
        folder = self.cfg.downloads / job["batch"]
        manifest_files = album.pop("ready", None)  # tagged in an earlier try whose upload failed
        if manifest_files and not all((folder / "ready" / f["name"]).is_file() for f in manifest_files):
            self.store.update(job, album=album)
            return self.retry_later(job, "the downloaded files disappeared")
        if not manifest_files:
            files = self._collect(job)
            if not files:
                return self.next_peer(job, "the files didn't pass the check")
            verdicts = [audio.check(p) for p in files.values()]
            if "damaged" in verdicts:
                return self.next_peer(job, "a file is damaged")
            # Some real masters stop at 16-20 kHz too. So another peer gets a chance once; if that copy
            # looks the same, it is the music and not the rip.
            if verdicts.count("lossy") * 2 > len(verdicts) and not album.get("doubted") and len(job["candidates"]) > 1:
                self.store.update(job, album={**album, "doubted": True})
                return self.next_peer(job, "lossless on the label, but it sounds like a converted MP3")
            ready = folder / "ready"
            ready.mkdir(exist_ok=True)
            manifest_files = []
            for (name, path), t in zip(files.items(), album["tracks"]):
                dest = ready / name
                path.replace(dest)
                audio.tag(dest, {"title": t["title"], "artist": t["artist"], "album": album["title"],
                                 "albumartist": album["artist"] if album["title"] else None, "date": album["year"],
                                 "tracknumber": t["no"], "discnumber": t["disc"]})
                manifest_files.append({"name": name, "size": dest.stat().st_size, "sha256": sha256(dest), "title": t["title"],
                                       "artist": t["artist"], "disc": t["disc"], "no": t["no"]})
            self.store.update(job, album={**album, "ready": manifest_files})
        cover = self.mb.cover(album["mbid"]) if album["mbid"] else None
        self.inbox.put(job["batch"], {f["name"]: folder / "ready" / f["name"] for f in manifest_files}, {
            "version": 1, "wanted_ids": self.store.wanted_ids(job["id"]), "artist": album["artist"], "album": album["title"],
            "year": album["year"], "cover": bool(cover), "files": manifest_files}, cover)
        self._clean(job)
        self.store.update(job, state="done", album=album, candidates=[], seen={}, note=None)
        self.store.report(job, "grabbed")
        log.info("job %s: in the inbox (%d files)", job["id"], len(manifest_files))

    # --- the queue page ---

    def show_queue(self) -> None:
        now, measured, rows = time.time(), {}, []
        waiting = sorted(self.store.jobs("queued"), key=lambda j: (-j["priority"], j["attempts"], j["id"]))
        for j in (self.store.jobs("downloading", "uploading") + waiting)[:QUEUE_SHOWN]:
            done, speed = sum(j["seen"].values()), None
            if j["state"] == "downloading":
                at, before = self.measured.get(j["id"], (now, done))
                speed = round(max(0, done - before) / (now - at)) if now > at else None
                measured[j["id"]] = (now, done)
            rows.append({"id": j["id"], "wanted_ids": self.store.wanted_ids(j["id"]), "kind": j["kind"], "artist": j["artist"][:300],
                         "title": (j["title"] or "")[:300] or None, "state": j["state"], "size": j["size"], "done": done, "speed": speed,
                         "note": (j["note"] or "")[:300] or None, "next_try": j["next_try"] or None})
        self.measured = measured
        for job_id in self.muse.queue({"jobs": rows, "used_today": self.store.used_today(), "daily_limit": self.cfg.daily_bytes,
                                       "blocked": self.blocked}):
            self.remove(job_id)

    def remove(self, job_id: int) -> None:
        """Someone took it off the list. Muse keeps asking until the job is gone, so a failure here is retried."""
        job = self.store.job(job_id)
        if not job or job["state"] not in ("queued", "downloading", "uploading"):
            return
        if job["state"] == "downloading" and job["candidates"]:
            self.slskd.cancel(job["candidates"][0]["username"], job["batch"])
        self._clean(job)
        self.store.delete(job_id)
        log.info("job %s: removed by hand", job_id)

    # --- loop ---

    def _try(self, what: str, fn, *a) -> bool:
        try:
            fn(*a)
            return True
        except Unavailable as e:
            log.warning("%s: %s", what, e)
        except Exception:
            log.exception("%s failed", what)
        return False

    def tick(self) -> None:
        for job in self.store.jobs("downloading"):
            self._try(f"job {job['id']}", self.advance, job)
        for job in self.store.jobs("uploading"):
            if job["next_try"] <= time.time() and not self._try(f"job {job['id']} upload", self.finish, job):
                self.store.update(job, next_try=time.time() + 300)
        self._try("reporting to Muse", self.flush_reports)
        if time.monotonic() - self.last_sync >= self.cfg.sync_seconds:
            self.last_sync = time.monotonic()
            self._try("wanted list", self.sync)
        self._try("next download", self._start_when_ready)
        self._try("queue", self.show_queue)

    def _start_when_ready(self) -> None:
        if not self.store.next_queued(time.time()):
            return
        if not self.slskd.ready():
            return self._say("slskd isn't logged in to Soulseek")
        job = self.store.next_queued(time.time())
        try:
            self.start_next()
        except Unavailable:
            raise
        except Exception as e:  # one odd item must not block the queue
            log.exception("job %s", job["id"])
            if current := self.store.job(job["id"]):
                self.retry_later(current, f"internal error: {type(e).__name__}")

    def run(self) -> None:
        log.info("digger started: %.0f GB per 24 h, discovery fetches the %s", self.cfg.daily_bytes / 1e9, self.cfg.discovery)
        while True:
            self.tick()
            time.sleep(self.cfg.poll_seconds)
