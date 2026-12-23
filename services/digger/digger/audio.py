"""Look inside a downloaded file: is it the audio it claims to be, and give it clean tags."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import mutagen
import numpy as np
import soundfile as sf

log = logging.getLogger("digger.audio")
TYPES = {".flac": "FLAC", ".mp3": "MP3", ".m4a": "MP4"}


def seconds(path: Path) -> float | None:
    """Length in seconds, or None when the file isn't what its extension says."""
    try:
        a = mutagen.File(path)
    except Exception:  # mutagen raises many kinds on hostile input
        return None
    if a is None or a.info is None or type(a).__name__ != TYPES.get(path.suffix.lower()):
        return None
    return float(a.info.length) or None


def check(path: Path) -> str:
    """'ok', 'damaged' (doesn't decode, or not to what was encoded) or 'lossy' (a FLAC that was
    probably made from an MP3). Only FLAC is looked into; the rest is 'ok'.

    MP3 and AAC encoders throw away everything above some frequency (16 kHz at 128 kbps, 20 at
    320), which leaves a cliff in the spectrum. Music that is just dull slopes down instead."""
    if path.suffix.lower() != ".flac":
        return "ok"
    n = 4096
    try:
        want = mutagen.File(path).info.md5_signature
        md5, power, blocks, frames = hashlib.md5(), np.zeros(n // 2 + 1), 0, 0
        window = np.hanning(n)
        with sf.SoundFile(path) as f:
            rate, bits, total = f.samplerate, {"PCM_S8": 8, "PCM_16": 16, "PCM_24": 24}.get(f.subtype), f.frames
            for x in f.blocks(blocksize=n * 64, dtype="int32", always_2d=True):
                frames += len(x)
                if bits:  # the encoder stored the MD5 of the samples, little-endian at their own width
                    raw = (x >> (32 - bits)).astype("<i4").reshape(-1, 1).view(np.uint8)
                    md5.update(raw[:, : bits // 8].tobytes())
                if len(x) >= n:  # one window out of each 64 is plenty for an average
                    power += np.abs(np.fft.rfft(x[:n].mean(axis=1) / 2**31 * window)) ** 2
                    blocks += 1
    except Exception as e:  # hostile or broken input
        log.info("does not decode: %s", type(e).__name__)
        return "damaged"
    if frames != total or (want and bits and int(md5.hexdigest(), 16) != want):
        return "damaged"
    if not blocks or rate < 44100:
        return "ok"
    return "lossy" if _cliff(10 * np.log10(power / blocks + 1e-20), rate / n) else "ok"


def _cliff(db: np.ndarray, hz: float) -> bool:
    """Does the spectrum fall off a cliff between 15 and 20.6 kHz, and stay down?"""
    def level(a: float, b: float) -> float:
        return float(np.mean(db[int(a / hz): int(b / hz)]))
    for edge in range(15000, 20700, 100):
        before, after = level(edge - 500, edge), level(edge + 400, edge + 900)
        if before - after > 25 and before - level(edge + 400, 21900) > 25:
            return True
    return False


def tag(path: Path, tags: dict[str, object]) -> None:
    """Replace the tags that matter with MusicBrainz' version; the rest of the file stays as it is."""
    a = mutagen.File(path, easy=True)
    if a is None:
        return
    if a.tags is None:
        a.add_tags()
    for k, v in tags.items():
        if v is None:
            continue
        try:
            a[k] = str(v)
        except (KeyError, ValueError):  # a key this format doesn't have
            log.debug("no %s tag in %s files", k, path.suffix)
    a.save()
