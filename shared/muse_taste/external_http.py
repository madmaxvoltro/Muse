"""HTTP clients for requests to the internet (TMDB, Trakt, ...), never for the home network.

Muse's own services, Radarr/Sonarr, Jellyfin and Mono are local and use plain clients. Anything
that leaves the house goes through MUSE_EXTERNAL_PROXY: the HTTP proxy of Muse's own gluetun
container (Mullvad WireGuard, `--profile vpn`), so the outside world sees a VPN address, not
the home IP. gluetun's firewall drops traffic when the tunnel is down, so a dead tunnel means
failed requests (served from cache where there is one), never a leak.

MUSE_EXTERNAL_REQUIRE_PROXY (default on): without a proxy, external features are off rather
than going out directly. Set it to 0 only on purpose.
"""

from __future__ import annotations

import logging
import os

import httpx

logger = logging.getLogger("muse.external_http")


def external_proxy() -> str | None:
    return (os.environ.get("MUSE_EXTERNAL_PROXY") or "").strip() or None


def proxy_required() -> bool:
    return (os.environ.get("MUSE_EXTERNAL_REQUIRE_PROXY") or "1").strip().lower() not in ("0", "false", "no", "off")


def external_allowed() -> bool:
    """Whether this process may make internet requests at all."""
    return external_proxy() is not None or not proxy_required()


def external_client(timeout: float = 20.0, what: str = "external requests") -> httpx.AsyncClient | None:
    """A client whose every request goes through the VPN proxy, or None when that isn't
    configured and the proxy is required (the caller then runs without the feature)."""
    proxy = external_proxy()
    if proxy is None:
        if proxy_required():
            logger.info("%s off: no MUSE_EXTERNAL_PROXY (the VPN proxy) and MUSE_EXTERNAL_REQUIRE_PROXY is on", what)
            return None
        logger.warning("%s go out directly from this machine's address (MUSE_EXTERNAL_REQUIRE_PROXY=0)", what)
        return httpx.AsyncClient(timeout=timeout, trust_env=False)
    # trust_env=False: only this proxy, never one picked up from the environment
    return httpx.AsyncClient(timeout=timeout, proxy=proxy, trust_env=False)
