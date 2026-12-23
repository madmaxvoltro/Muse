"""Which peer has the right files? Pure functions, no network.

An album candidate is one folder of one peer (CD1/CD2 subfolders count as one) that has a file
for *every* track MusicBrainz lists, by title and by length. Better no album than a wrong or
incomplete one: the digger simply tries again later.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from statistics import median

LENGTH_SLACK = 8  # seconds between MusicBrainz' length and the file's
LOSSY_MIN_KBPS = 220  # V0 MP3 averages just above this
ALAC_MIN_KBPS = 400  # an .m4a above this is Apple Lossless; AAC stops at 320
LOSSLESS = 80  # tiers from here up are lossless

_FEAT = re.compile(r"\s*[\(\[]?\b(?:feat\.?|ft\.?|featuring)\s.*$", re.I)
_LEAD_NO = re.compile(r"^\s*(?:[a-d]?\d{1,3}|cd\s*\d+)(?:\s*[-._]\s*\d{1,3})?(?:\s*[-._)\]]+\s*|\s+)", re.I)
_DISC = re.compile(r"^(?:cd|disc|disk)[\s._-]*\d+\b", re.I)
# A different recording of the song, unless the wanted title says so too
_OTHER_VERSION = re.compile(r"\b(live|remix|rmx|instrumental|karaoke|acoustic|demo|cover|tribute|nightcore|sped up|slowed|acapella|a cappella|8d)\b", re.I)


def norm(s: str | None) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold().replace("&", "and")
    return "".join(c for c in s if c.isalnum())


def split_path(path: str) -> tuple[str, str]:
    folder, _, name = path.replace("/", "\\").rpartition("\\")
    return folder, name


def query(*parts: str | None) -> str:
    """Soulseek matches whole words; punctuation, and a leading '-' above all, gets in the way."""
    text = _FEAT.sub("", " ".join(p for p in parts if p))
    return re.sub(r"\s+", " ", "".join(c if c.isalnum() else ("" if c in "'’" else " ") for c in text)).strip()


def title_fits(name: str, title: str, artist: str = "") -> float:
    """0..1: how sure we are that a file called `name` is the song `title`."""
    stem = name.rsplit(".", 1)[0].replace("_", " ")
    clean = _FEAT.sub("", title) or title
    for word in _OTHER_VERSION.findall(stem):
        if not re.search(rf"\b{re.escape(word)}\b", f"{title} {artist}", re.I):
            return 0.0
    want = norm(clean)
    if not want:
        return 0.0
    bare = _LEAD_NO.sub("", stem)
    options = {norm(_FEAT.sub("", x)) for x in (stem, bare, bare.split(" - ")[-1])}
    if artist:
        options |= {o.replace(norm(artist), "", 1) for o in set(options)}
    if want in options:
        return 1.0
    best = max(SequenceMatcher(None, want, o).ratio() for o in options)
    if len(want) >= 6 and any(want in o for o in options):
        best = max(best, 0.9)
    return best if best >= 0.85 else 0.0


def tier(f: dict, allow_lossy: bool = True) -> int:
    """0 = not good enough; else higher is better."""
    ext = split_path(f["filename"])[1].rsplit(".", 1)[-1].lower()
    if ext == "flac":
        return 90 if (f.get("bitDepth") or 16) > 16 or (f.get("sampleRate") or 44100) > 48000 else 100  # CD quality saves budget
    if ext in ("mp3", "m4a"):
        kbps = f.get("bitRate") or (f["size"] * 8 / 1000 / f["length"] if f.get("length") else 0)
        if ext == "m4a" and kbps >= ALAC_MIN_KBPS:
            return 80
        if not allow_lossy:
            return 0
        if kbps >= 315:
            return 60
        if kbps >= LOSSY_MIN_KBPS:
            return 50
    return 0


def _peer(r: dict) -> float:
    """Free slot, short queue, fast: at most 25 points, so it never beats a better format."""
    speed = min(10.0, math.log10(max(1, r.get("uploadSpeed") or 1)) * 10 / 7)  # full marks at 10 MB/s
    return (15 if r.get("hasFreeUploadSlot") else 0) + speed - min(20, (r.get("queueLength") or 0) / 5)


def _length_ok(f: dict, seconds: int | None) -> bool:
    return not f.get("length") or not seconds or abs(f["length"] - seconds) <= LENGTH_SLACK


def _pick(track: dict, files: list[dict], used: set[str]) -> tuple[dict, float] | None:
    best = None
    for f in files:
        if f["filename"] in used or not _length_ok(f, track["seconds"]):
            continue
        folder, name = split_path(f["filename"])
        fit = title_fits(name, track["title"], track["artist"])
        if fit <= 0:
            continue
        number = re.match(r"\s*(?:\d[-.])?0*(\d+)", name)
        disc = re.search(r"(\d+)\s*$", folder) if _DISC.match(split_path(folder)[1]) else None
        key = (fit, bool(number and int(number[1]) == track["no"]), bool(disc and int(disc[1]) == track["disc"]))
        if best is None or key > best[0]:
            best = (key, f)
    return (best[1], best[0][0]) if best else None


def rank_albums(responses: list[dict], album: dict, *, allow_lossy: bool = True, max_bytes: int = 0) -> list[dict]:
    out = []
    for r in responses:
        folders: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for f in r.get("files") or []:
            t = tier(f, allow_lossy)
            if not t:
                continue
            folder, name = split_path(f["filename"])
            parent, last = split_path(folder)
            # formats never mix: a folder with FLAC and MP3 is two candidates
            folders[(parent if _DISC.match(last) else folder, name.rsplit(".", 1)[-1].lower())].append({**f, "tier": t})
        for files in folders.values():
            if len(files) < len(album["tracks"]):
                continue
            used: set[str] = set()
            chosen, fits = [], []
            for track in album["tracks"]:
                hit = _pick(track, files, used)
                if not hit:
                    break
                used.add(hit[0]["filename"])
                chosen.append(hit[0])
                fits.append(hit[1])
            else:
                size = sum(f["size"] for f in chosen)
                if max_bytes and size > max_bytes:
                    continue
                worst = min(chosen, key=lambda f: f["tier"])
                out.append(_candidate(r, chosen, album["tracks"], worst, worst["tier"] + _peer(r) + 10 * sum(fits) / len(fits)))
    return _compare(out)


def rank_tracks(responses: list[dict], album: dict, *, allow_lossy: bool = True, max_bytes: int = 0) -> list[dict]:
    """The same for a single song; here the path must name the artist, there is no folder to vouch for it."""
    track = album["tracks"][0]
    out = []
    for r in responses:
        for f in r.get("files") or []:
            t = tier(f, allow_lossy)
            if not t or (max_bytes and f["size"] > max_bytes) or not _length_ok(f, track["seconds"]):
                continue
            name = split_path(f["filename"])[1]
            fit = title_fits(name, track["title"], track["artist"])
            if fit and norm(_FEAT.sub("", track["artist"])) in norm(f["filename"]):
                out.append(_candidate(r, [f], [track], {**f, "tier": t}, t + _peer(r) + 10 * fit))
    return _compare(out)


def _candidate(r: dict, files: list[dict], tracks: list[dict], worst: dict, score: float) -> dict:
    timed = [(f["size"], f.get("length") or t["seconds"]) for f, t in zip(files, tracks) if f.get("length") or t["seconds"]]
    ext = split_path(worst["filename"])[1].rsplit(".", 1)[-1].lower()
    return {"username": r["username"], "score": score, "size": sum(f["size"] for f in files),
            "files": [{"filename": f["filename"], "size": f["size"]} for f in files],
            "tier": worst["tier"], "format": [ext, worst.get("bitDepth") or 16, worst.get("sampleRate") or 44100],
            "kbps": round(sum(b for b, _ in timed) * 8 / 1000 / sum(s for _, s in timed)) if timed else None}


def _compare(found: list[dict]) -> list[dict]:
    """Best first, after comparing the lossless copies with each other. The same music in the same
    format takes about the same space everywhere, so a copy far smaller than the rest is suspect; and
    of the normal ones, the rip most people have is the safest choice. (A FLAC made from a good MP3 is
    only a few percent smaller: audio.check looks for those after the download.)"""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for c in found:
        if c["tier"] >= LOSSLESS and c["kbps"]:
            groups[tuple(c["format"])].append(c)
    for group in groups.values():
        if len(group) < 4:  # too few to say what is normal
            continue
        normal = median(c["kbps"] for c in group)
        alike = [sum(abs(o["kbps"] - c["kbps"]) <= c["kbps"] * 0.005 for o in group) for c in group]
        for c, n in zip(group, alike):
            c["score"] += 5 * n / max(alike)
            if c["kbps"] < normal * 0.85:
                c["score"] -= 30
    for c in found:
        c["score"] = round(c["score"], 1)
    return sorted(found, key=lambda c: (-c["score"], c["size"]))
