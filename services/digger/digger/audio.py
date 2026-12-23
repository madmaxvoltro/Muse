"""Look inside a downloaded file: is it the audio it claims to be, and give it clean tags."""

from __future__ import annotations

import logging
from pathlib import Path

import mutagen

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
