"""TMDB is asked once per title (cache), only over the VPN proxy, and Radarr's Discover list
feeds the curator without any key."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT / "services" / "curator"))

from muse_taste import external_http  # noqa: E402
from muse_taste import tmdb as tmdb_mod  # noqa: E402
from muse_taste.tmdb import TMDBClient  # noqa: E402


class MemoryCache:
    """TMDBCache's interface without Postgres; `age` makes entries look old."""

    def __init__(self):
        self.rows: dict[str, tuple[object, float]] = {}

    async def get(self, key):
        return self.rows.get(key)

    async def put(self, key, body):
        self.rows[key] = (body, time.time())

    def age(self, seconds: float):
        self.rows = {k: (b, at - seconds) for k, (b, at) in self.rows.items()}


class FakeTMDB:
    def __init__(self):
        self.calls: list[str] = []
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("tunnel down")
        self.calls.append(request.url.path)
        if request.url.path == "/3/movie/1":
            return httpx.Response(404)
        if request.url.path.startswith("/3/trending/"):
            return httpx.Response(200, json={"results": [{"id": 7, "title": "Hot", "genre_ids": []}]})
        return httpx.Response(200, json={"id": 603, "title": "The Matrix", "genres": [{"id": 1, "name": "Action"}]})


def client(fake: FakeTMDB, cache: MemoryCache) -> TMDBClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    return TMDBClient("eyJtoken", http, rate_per_sec=1000, cache=cache)


def test_a_title_is_asked_for_once_and_kept():
    fake, cache = FakeTMDB(), MemoryCache()

    async def go():
        t = client(fake, cache)
        a = await t._get("/movie/603")
        cache.age(400 * 86400)  # over a year later: titles are kept for good by default
        b = await t._get("/movie/603")
        return a, b

    a, b = asyncio.run(go())
    assert a == b and a["title"] == "The Matrix"
    assert fake.calls == ["/3/movie/603"]
    assert all("eyJtoken" not in k for k in cache.rows)  # the credential never ends up in the cache key


def test_missing_titles_are_remembered():
    fake, cache = FakeTMDB(), MemoryCache()

    async def go():
        t = client(fake, cache)
        return await t._get("/movie/1"), await t._get("/movie/1")

    assert asyncio.run(go()) == (None, None)
    assert fake.calls == ["/3/movie/1"]


def test_lists_refresh_and_a_dead_tunnel_serves_the_cached_copy():
    fake, cache = FakeTMDB(), MemoryCache()

    async def go():
        t = client(fake, cache)
        first = await t._get("/trending/movie/week", page=1)
        cache.age(tmdb_mod.LIST_CACHE_HOURS * 3600 + 60)  # stale list: asked again
        await t._get("/trending/movie/week", page=1)
        cache.age(tmdb_mod.LIST_CACHE_HOURS * 3600 + 60)
        fake.down = True  # VPN down: the old list is better than nothing
        stale = await t._get("/trending/movie/week", page=1)
        return first, stale

    first, stale = asyncio.run(go())
    assert fake.calls == ["/3/trending/movie/week", "/3/trending/movie/week"]
    assert stale == first


def test_no_cached_copy_and_no_tunnel_is_an_error():
    fake, cache = FakeTMDB(), MemoryCache()
    fake.down = True
    with pytest.raises(httpx.ConnectError):
        asyncio.run(client(fake, cache)._get("/movie/603"))


def test_internet_requests_need_the_vpn_proxy(monkeypatch):
    monkeypatch.delenv("MUSE_EXTERNAL_PROXY", raising=False)
    monkeypatch.delenv("MUSE_EXTERNAL_REQUIRE_PROXY", raising=False)
    assert external_http.external_client() is None  # default: no proxy, no internet
    assert not external_http.external_allowed()

    monkeypatch.setenv("MUSE_EXTERNAL_PROXY", "http://vpn:8888")
    c = external_http.external_client()
    assert c is not None and external_http.external_allowed()
    asyncio.run(c.aclose())

    monkeypatch.delenv("MUSE_EXTERNAL_PROXY")
    monkeypatch.setenv("MUSE_EXTERNAL_REQUIRE_PROXY", "0")  # only on purpose
    c = external_http.external_client()
    assert c is not None
    asyncio.run(c.aclose())


@pytest.mark.parametrize("url,home", [
    ("http://10.0.0.5/cal.ics", True), ("http://100.70.1.2:8080/x", True), ("http://nas.lan/x", True), ("http://homeassistant:8123/", True),
    ("http://[fd00::1]/", True), ("https://calendar.google.com/x.ics", False), ("http://8.8.8.8/", False), ("http://lan.example.com/", False),
    ("http://10.0.0.5.example.com/", False), ("nonsense", False)])
def test_what_counts_as_home(url, home):
    assert external_http.is_home(url) is home


def test_catalog_asks_nothing_without_the_vpn(monkeypatch):
    monkeypatch.delenv("MUSE_EXTERNAL_PROXY", raising=False)
    monkeypatch.delenv("MUSE_EXTERNAL_REQUIRE_PROXY", raising=False)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "catalog"))
    from music_catalog import clients

    http = clients.Http()
    assert http.client is None and asyncio.run(http.get("https://musicbrainz.org/ws/2/artist")) is None


class Embedder:
    def embed(self, texts):
        return np.ones((len(texts), 8), dtype=np.float32)


def test_radarr_discover_feeds_new_films_only(monkeypatch):
    monkeypatch.setenv("MUSE_ENCRYPTION", "off")
    from arr_client import ArrConfig
    import discovery

    listing = [
        {"tmdbId": 11, "title": "Star Wars", "year": 1977, "genres": ["Adventure"], "overview": "Space.", "ratings": {"tmdb": {"value": 8.2, "votes": 20000}}},
        {"tmdbId": 603, "title": "The Matrix", "isExisting": True},  # already in Radarr
        {"tmdbId": 99, "title": "Nope", "isExcluded": True},  # the admin excluded it in Radarr
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v3/importlist/movie" and request.headers["X-Api-Key"] == "rk"
        return httpx.Response(200, json=listing)

    cfg = ArrConfig(radarr_url="http://radarr:7878", radarr_api_key="rk", sonarr_url="", sonarr_api_key="")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await discovery.radarr_discover_candidates(c, cfg, Embedder())

    cands = asyncio.run(go())
    assert [c.payload["real_key"] for c in cands] == ["tmdb:movie:11"]
    assert cands[0].vote_average == 8.2
