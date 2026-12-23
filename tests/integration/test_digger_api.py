"""The digger's two calls on the query API, on a real database: what its key opens and what it doesn't."""

from __future__ import annotations

import asyncio
import uuid

import asyncpg
import httpx

from conftest import ROOT
from muse_testkit import load_module, load_package


def test_digger_key_opens_the_wanted_list_and_nothing_else(db_dsn, monkeypatch):
    monkeypatch.setenv("MUSE_DATABASE_URL", db_dsn)
    monkeypatch.setenv("MUSE_DIGGER_KEY", "digger-secret")
    app = ROOT / "services" / "query-api" / "app"
    load_package("queryapi_digger", app)
    q = load_module("queryapi_digger.main", app / "main.py")

    async def go():
        db = await asyncpg.connect(db_dsn)

        async def add(title, status="wanted"):
            return str(await db.fetchval(
                "INSERT INTO wanted (user_id, kind, artist_name, title, reason, score, origin, status, dedupe_key) "
                "VALUES ($1, 'release', 'A', $2, 'because Max loves A', 0.8, 'new_release', $3, $2) RETURNING id", uuid.uuid4(), title, status))

        one, no, have = await add("One"), await add("No", "dismissed"), await add("Have", "in_library")
        key = {"X-Muse-Digger-Key": "digger-secret"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=q.app), base_url="http://t") as c:
            r = await c.get("/v1/digger/wanted", headers=key)
            assert [w["id"] for w in r.json()["wanted"]] == [one]
            assert not {"user_id", "reason"} & set(r.json()["wanted"][0])  # not whose wish, not why

            for h in ({}, {"X-Muse-Digger-Key": "wrong"}, {"X-Muse-Digger-Key": ""}, {"X-Muse-Api-Key": "digger-secret"}):
                assert (await c.get("/v1/digger/wanted", headers=h)).status_code == 401
            for path in ("/v1/wanted", "/v1/users", "/v1/catalog/artists"):
                assert (await c.get(path, headers=key)).status_code == 401

            async def put(wid, status):
                r = await c.put(f"/v1/digger/wanted/{wid}", headers=key, json={"status": status, "external_id": "digger:1"})
                return r.status_code, r.json().get("status")

            assert await put(one, "grabbed") == (200, "grabbed")
            assert await put(one, "in_library") == (200, "in_library")
            assert await put(one, "wanted") == (200, "in_library")  # a late report changes nothing
            assert await put(no, "grabbed") == (200, "dismissed")
            assert (await put(have, "dismissed"))[0] == 422
            assert (await put(uuid.uuid4(), "failed"))[0] == 404
        await db.close()

    asyncio.run(go())
