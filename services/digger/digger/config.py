"""Settings from the environment. Every credential can be NAME or NAME_FILE (a mounted secret)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

GB = 1_000_000_000


def env(name: str, default: str = "") -> str:
    return os.environ.get(name) or default


def secret(name: str) -> str:
    path = os.environ.get(f"{name}_FILE")
    if path and Path(path).is_file():
        return Path(path).read_text().strip()
    return env(name).strip()


def flag(name: str, default: bool) -> bool:
    return env(name, "true" if default else "false").lower() in ("1", "true", "yes", "on")


def _prefix(value: str) -> str:
    value = value.strip("/")
    return f"{value}/" if value else ""


@dataclass
class S3Settings:
    endpoint: str = field(default_factory=lambda: env("DIGGER_S3_ENDPOINT"))
    bucket: str = field(default_factory=lambda: env("DIGGER_S3_BUCKET"))
    region: str = field(default_factory=lambda: env("DIGGER_S3_REGION", "us-east-1"))
    prefix: str = field(default_factory=lambda: _prefix(env("DIGGER_S3_PREFIX", "inbox")))
    access_key: str = field(default_factory=lambda: secret("DIGGER_S3_ACCESS_KEY"), repr=False)
    secret_key: str = field(default_factory=lambda: secret("DIGGER_S3_SECRET_KEY"), repr=False)


@dataclass
class MuseSettings:
    url: str = field(default_factory=lambda: env("DIGGER_MUSE_URL").rstrip("/"))  # the query API
    key: str = field(default_factory=lambda: secret("DIGGER_MUSE_KEY"), repr=False)
    ca: str = field(default_factory=lambda: env("DIGGER_MUSE_CA"))  # Muse's own root certificate


@dataclass
class RunSettings:
    slskd_url: str = field(default_factory=lambda: env("DIGGER_SLSKD_URL", "http://vpn:5030").rstrip("/"))
    slskd_key: str = field(default_factory=lambda: secret("DIGGER_SLSKD_KEY"), repr=False)
    downloads: Path = field(default_factory=lambda: Path(env("DIGGER_DOWNLOADS", "/downloads")))
    state: Path = field(default_factory=lambda: Path(env("DIGGER_STATE", "/state")))
    proxy: str = field(default_factory=lambda: env("DIGGER_PROXY"))  # public databases go through this

    daily_bytes: int = field(default_factory=lambda: int(float(env("DIGGER_DAILY_GB", "30")) * GB))
    total_bytes: int = field(default_factory=lambda: int(float(env("DIGGER_TOTAL_GB", "0")) * GB))  # 0 = no limit
    max_album_bytes: int = field(default_factory=lambda: int(float(env("DIGGER_MAX_ALBUM_GB", "3")) * GB))
    min_free_bytes: int = field(default_factory=lambda: int(float(env("DIGGER_MIN_FREE_GB", "10")) * GB))

    discovery: str = field(default_factory=lambda: env("DIGGER_DISCOVERY", "album"))  # album | track
    allow_lossy: bool = field(default_factory=lambda: flag("DIGGER_ALLOW_LOSSY", True))
    # how many searches (now, 6 h, 1 day, 3 days...) must find nothing lossless before MP3/AAC will do
    lossless_tries: int = field(default_factory=lambda: int(env("DIGGER_LOSSLESS_TRIES", "2")))
    min_score: float = field(default_factory=lambda: float(env("DIGGER_MIN_SCORE", "0")))
    parallel: int = field(default_factory=lambda: int(env("DIGGER_PARALLEL", "3")))
    stall_seconds: int = field(default_factory=lambda: int(float(env("DIGGER_STALL_MINUTES", "30")) * 60))
    search_seconds: int = field(default_factory=lambda: int(env("DIGGER_SEARCH_SECONDS", "20")))
    search_gap: int = field(default_factory=lambda: int(env("DIGGER_SEARCH_GAP_SECONDS", "20")))
    sync_seconds: int = field(default_factory=lambda: int(env("DIGGER_SYNC_SECONDS", "600")))
    poll_seconds: int = field(default_factory=lambda: int(env("DIGGER_POLL_SECONDS", "10")))


@dataclass
class ImportSettings:
    mono_url: str = field(default_factory=lambda: env("MUSE_MONO_URL").rstrip("/"))
    mono_token: str = field(default_factory=lambda: secret("DIGGER_MONO_ADMIN_TOKEN"), repr=False)
    interval: int = field(default_factory=lambda: int(env("DIGGER_IMPORT_SECONDS", "120")))
    tmp: Path = field(default_factory=lambda: Path(env("DIGGER_IMPORT_TMP", "/work")))
