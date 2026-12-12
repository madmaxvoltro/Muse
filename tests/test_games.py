"""Video games (item_type `game`, source `umbra`): schema and weights, content understanding,
canonical identity and documents, taste signals, the per-person library, "Because you played"
and, end to end, Umbra's events -> recommendations for a family profile, linking."""

from __future__ import annotations

import sys
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from muse_testkit import ROOT, load_module, load_package

sys.path.insert(0, str(ROOT / "services" / "embedding-worker"))
import content  # noqa: E402

from muse_schema import Event, default_weight, game_play_weight, source_user_id  # noqa: E402
from muse_schema.games import game_modes, normalize_game, pegi_rating  # noqa: E402
from muse_schema.ratings import min_age, within  # noqa: E402
from muse_taste.canon import canon_key, domain_of, is_weak_key  # noqa: E402
from muse_taste.documents import build_document, build_tags, merged_fields  # noqa: E402
from muse_taste.signals import SignalEvent, aggregate  # noqa: E402

NOW = datetime(2026, 11, 26, 20, 0, tzinfo=timezone.utc)

VALHEIM = {"title": "Valheim", "genres": ["Adventure", "Indie", "RPG"], "themes": ["Survival", "Open world", "Fantasy"],
           "game_modes": ["Single player", "Co-operative", "Multiplayer"], "pegi": 16, "igdb_id": 26856,
           "cover_url": "https://images.igdb.com/igdb/image/upload/t_cover_big/co1xyz.jpg",
           "summary": "A brutal exploration and survival game for 1-10 players set in a procedurally generated purgatory inspired by viking culture.",
           "keywords": ["vikings", "crafting", "base building", "norse mythology"]}


def _rec_games():
    """The recommendation API's games module, without loading the whole service."""
    if "recapi.games" in sys.modules:
        return sys.modules["recapi.games"]
    return load_module("recapi_games_unit", ROOT / "services" / "recommendation-api" / "app" / "games.py")


# --- schema ---------------------------------------------------------------------------------------


def test_schema_accepts_umbra_game_events():
    e = Event(user_id=uuid.uuid4(), source="umbra", source_item_id="steam:1245620", item_type="game", action="played",
              metadata={"title": "Elden Ring", "minutes_played": 95})
    assert e.source.value == "umbra" and e.item_type.value == "game"
    for action in ("completed", "favorited", "skipped", "cataloged", "removed"):
        Event(user_id=uuid.uuid4(), source="umbra", source_item_id="steam:1", item_type="game", action=action)


def test_game_session_weight_grows_with_minutes():
    w = [game_play_weight(m) for m in (0, 5, 20, 60, 120, 240, 2000)]
    assert w == sorted(w) and w[0] == pytest.approx(0.05) and w[-1] <= 1.0
    assert 0.2 < game_play_weight(20) < 0.3 and 0.5 < game_play_weight(60) < 0.6 and 0.7 < game_play_weight(120) < 0.8
    assert game_play_weight(None) == 0.3  # unknown length: the plain `played` default

    def ev(**kw):
        return Event(user_id=uuid.uuid4(), source="umbra", source_item_id="steam:1", item_type="game", **kw)

    assert default_weight(ev(action="played", metadata={"minutes_played": 120})) == game_play_weight(120)
    assert default_weight(ev(action="played", duration_ms=60 * 60_000)) == game_play_weight(60)
    assert default_weight(ev(action="completed")) == 1.0 and default_weight(ev(action="skipped")) == -0.5
    track = Event(user_id=uuid.uuid4(), source="mono", source_item_id="t", item_type="track", action="played", metadata={"minutes_played": 99})
    assert default_weight(track) == 0.3  # minutes only mean something for games


def test_source_user_id_is_stable():
    a = source_user_id("umbra", "host-1", "2")
    assert a == source_user_id("umbra", "host-1", 2) and uuid.UUID(a)
    assert a != source_user_id("umbra", "host-1", "3") != source_user_id("mono", "host-1", "2")


def test_game_metadata_normalisation_and_pegi():
    assert game_modes(["Single player", "Co-operative", "Split screen", "Battle Royale", "nonsense"]) == ["single-player", "co-op", "multiplayer"]
    assert pegi_rating(12) == pegi_rating("PEGI 12") == pegi_rating("pegi-12") == "PEGI 12"
    assert pegi_rating(13) is None and pegi_rating(None) is None and pegi_rating(True) is None
    md = normalize_game(VALHEIM)
    assert md["official_rating"] == "PEGI 16" and md["igdb_id"] == "26856" and md["description"].startswith("A brutal")
    assert min_age("PEGI 16") == 16 and min_age("PEGI 3") == 3 and min_age("USK 12") == 12
    assert within("PEGI 12", 12) and not within("PEGI 16", 12)


# --- content understanding (multi-space engine) ---------------------------------------------------


def test_game_text_and_payload():
    text = content.item_text(VALHEIM)
    assert text.startswith("Valheim")
    for part in ("A brutal exploration and survival game", "Adventure Indie RPG", "Themes: Survival, Open world, Fantasy",
                 "Game modes: single-player, co-op, multiplayer", "Keywords: vikings, crafting, base building, norse mythology"):
        assert part in text, part
    pl = content.content_payload("umbra", "steam:892970", "game", {**VALHEIM, "minutes_played": 30, "installed": True})
    assert pl["official_rating"] == "PEGI 16" and pl["game_modes"] == ["single-player", "co-op", "multiplayer"]
    assert pl["cover_url"].startswith("https://") and pl["igdb_id"] == "26856" and pl["themes"][0] == "Survival"
    assert "installed" not in pl and "minutes_played" not in pl  # per-person state, not item facts
    merged = content.merge_metadata({"title": "Valheim"}, {"installed": False, "minutes_played": 10, "genres": ["RPG"]})
    assert merged == {"title": "Valheim", "genres": ["RPG"]}


def test_game_sessions_collapse_per_day():
    day = NOW.replace(hour=12)
    rows = [{"source": "umbra", "source_item_id": "steam:1", "item_type": "game", "action": "played", "action_weight": w,
             "timestamp": day + timedelta(hours=h)} for h, w in ((0, 0.3), (2, 0.8), (5, 0.1))]
    out = content.collapse_events(rows)
    assert [w for _, w in out] == [0.8]  # one evening with the game: the longest session counts


# --- taste engine: identity, documents, signals --------------------------------------------------------


def test_game_canon_keys():
    assert domain_of("game") == "games"
    assert canon_key("umbra", "steam:892970", "game", {"igdb_id": 26856}) == "igdb:26856"
    assert canon_key("umbra", "steam:892970", "game", {"external_ids": {"igdb": "26856"}}) == "igdb:26856"
    assert canon_key("umbra", "steam:892970", "game", {"title": "Valheim"}) == "game:steam:892970"
    assert canon_key("umbra", "Steam:892970", "game", {}) == "game:steam:892970"
    assert canon_key("umbra", "local-42", "game", {}) == "umbra:local-42"
    assert not is_weak_key("igdb:26856") and not is_weak_key("game:steam:1") and is_weak_key("umbra:local-42")


def test_game_document_and_tags():
    f = merged_fields("game", VALHEIM, None, {"tone": ["tense"], "themes": ["exploration"]})
    doc = build_document(f)
    assert doc.startswith("Valheim. Video game.")
    assert "Themes: Survival, Open world, Fantasy, exploration." in doc
    assert "Game modes: single-player, co-op, multiplayer." in doc
    assert "Keywords: vikings, crafting, base building, norse mythology." in doc and "procedurally generated purgatory" in doc
    assert f["certification"] == "PEGI 16"
    tags = build_tags(f)
    for t in ("g:rpg", "th:survival", "th:open world", "m:co op", "m:single player", "k:base building", "t:tense"):
        assert t in tags, t


def _sig(action, minutes=None, days_ago=1.0, total=None):
    md = {}
    if minutes is not None:
        md["minutes_played"] = minutes
    if total is not None:
        md["total_minutes"] = total
    return SignalEvent(key="igdb:1", item_type="game", action=action, action_weight=0.5, timestamp=NOW - timedelta(days=days_ago),
                       source="umbra", metadata=md)


def test_game_signals_from_playtime():
    long = aggregate([_sig("played", 120, 9), _sig("played", 180, 5), _sig("played", 240, 1)], now=NOW)["igdb:1"]
    short = aggregate([_sig("played", 90, 1)], now=NOW)["igdb:1"]
    assert long.preference > short.preference > 0 and long.seen and long.in_progress
    assert "9 h played" in long.evidence
    total = aggregate([_sig("played", 30, 1, total=1200)], now=NOW)["igdb:1"]
    assert total.preference > long.preference  # 20 hours reported by the host count, not just this session
    done = aggregate([_sig("played", 60, 3), _sig("completed", days_ago=1)], now=NOW)["igdb:1"]
    assert done.preference > short.preference and not done.in_progress and "finished" in done.evidence
    tried = aggregate([_sig("played", 4, 40)], now=NOW)["igdb:1"]
    assert tried.preference < 0 and tried.abandoned
    skipped = aggregate([_sig("skipped", days_ago=1)], now=NOW)["igdb:1"]
    assert skipped.preference < 0 and skipped.seen


# --- the library and "Because you played" ---------------------------------------------------------------


def _row(action, sid, hours_ago, **md):
    return {"source": "umbra", "source_item_id": sid, "action": action, "action_weight": md.pop("w", 0.0),
            "timestamp": NOW - timedelta(hours=hours_ago), "metadata": md}


def test_library_state_and_filters():
    G = _rec_games()
    lib = G.library_state([
        _row("cataloged", "steam:1", 50, installed=False),
        _row("played", "steam:1", 10),  # streamed it: it was installed by then
        _row("cataloged", "steam:2", 50, installed=True),
        _row("cataloged", "steam:2", 5, installed=False),  # uninstalled later
        _row("cataloged", "steam:3", 50, installed=True),
        _row("removed", "steam:3", 2),
        _row("cataloged", "steam:4", 50),  # install state unknown
        _row("cataloged", "steam:5", 50, installed=True, owned=False),  # e.g. a family-shared game taken back
    ])
    assert lib["umbra:steam:1"].installed is True and lib["umbra:steam:2"].installed is False
    assert not lib["umbra:steam:3"].owned and lib["umbra:steam:4"].installed is None and not lib["umbra:steam:5"].owned
    st = G.GameState(library=lib)
    assert G.keep("umbra:steam:1", st) and G.keep("umbra:steam:2", st) and not G.keep("umbra:steam:3", st)
    assert not G.keep("umbra:steam:99", st)  # not in this person's library
    assert G.keep("igdb:1", st)  # non-library sources aren't owned per person
    assert [k for k in lib if G.keep(k, st, installed=False)] == ["umbra:steam:2"]
    assert [k for k in lib if G.keep(k, st, installed=True)] == ["umbra:steam:1"]
    assert not G.keep("igdb:1", st, installed=False)


def test_because_you_played_anchor():
    G = _rec_games()
    strengths = G.play_strength([
        _row("played", "steam:892970", 30, w=0.8, title="Valheim"),
        _row("played", "steam:892970", 6, w=0.9, title="Valheim"),
        _row("played", "steam:1245620", 3, w=0.3, title="Elden Ring"),
        _row("skipped", "steam:9", 3, w=-0.5, title="Nope"),
    ], NOW)
    anchors = G.pick_anchors(strengths)
    assert [a.key for a in anchors] == ["umbra:steam:892970", "umbra:steam:1245620"]
    anchors[0].vector, anchors[1].vector = [1.0, 0.0, 0.1], [0.0, 1.0, 0.1]
    a, sim = G.because([0.9, 0.2, 0.0], anchors)
    assert a.title == "Valheim" and sim > 0.9
    assert G.because([0.0, 0.0, 1.0], anchors) is None  # not close to anything played
    assert G.because([0.9, 0.2, 0.0], anchors, exclude="umbra:steam:892970") is None  # a game never explains itself
    assert G.because([0.1, 0.9, 0.0], anchors)[0].title == "Elden Ring"


def test_describe_says_because_you_played():
    from test_flow import services

    services()
    E = sys.modules["recapi.multispace"]
    it = E.Item(source="umbra", source_item_id="steam:962130", item_type="game", similarity=0.5, recency_of_similar_days=3,
                within_user_popularity=0.2, completion_rate=0.0, confidence=0.8, genres=["Survival"], title="Grounded")
    it.features = {"similarity": 0.5, "anchor_sim": 0.7}
    it.because = {"source": "umbra", "source_item_id": "steam:892970", "title": "Valheim", "similarity": 0.7}
    it.installed = False
    why = E.describe(it, [], None)
    assert why[0] == "Because you played Valheim" and "In your library, not installed yet" in why


# --- end to end: Umbra -> ingestion -> worker -> recommendations (needs Postgres) -------------------------

HOST = "umbra-host-1"
DAD = uuid.UUID(source_user_id("umbra", HOST, "1"))
KID = uuid.UUID(source_user_id("umbra", HOST, "2"))
JF = uuid.UUID("44444444-4444-4444-4444-444444444444")

GAMES = {
    "steam:892970": VALHEIM,
    "steam:962130": {"title": "Grounded", "genres": ["Adventure", "Indie"], "themes": ["Survival", "Open world"],
                     "game_modes": ["Single player", "Co-operative"], "pegi": 12,
                     "summary": "Shrunk to the size of an ant, survive and build a base in a dangerous backyard with friends.",
                     "keywords": ["crafting", "base building", "insects"]},
    "steam:648800": {"title": "Raft", "genres": ["Adventure", "Indie"], "themes": ["Survival"], "game_modes": ["co-op"], "pegi": 12,
                     "summary": "Survive on a raft in the open ocean: gather debris, craft and build your base with friends.",
                     "keywords": ["crafting", "ocean", "base building"]},
    "steam:322330": {"title": "Don't Starve Together", "genres": ["Adventure", "Indie"], "themes": ["Survival", "Fantasy"],
                     "game_modes": ["co-op", "multiplayer"], "pegi": 12,
                     "summary": "A survival game of science and magic: gather, craft and build a base with friends in the wilderness.",
                     "keywords": ["crafting", "base building"]},
    "steam:413150": {"title": "Stardew Valley", "genres": ["Simulator", "RPG"], "themes": ["Sandbox"], "game_modes": ["single", "co-op"],
                     "pegi": 7, "summary": "Inherit your grandfather's old farm plot; grow crops, raise animals and befriend the town.",
                     "keywords": ["farming", "relaxing"]},
    "steam:1551360": {"title": "Forza Horizon 5", "genres": ["Racing", "Sport"], "themes": ["Open world"], "game_modes": ["multiplayer"],
                      "pegi": 3, "summary": "Drive hundreds of cars through the vibrant landscapes of Mexico in a racing festival.",
                      "keywords": ["cars", "racing"]},
    "steam:1245620": {"title": "Elden Ring", "genres": ["RPG", "Adventure"], "themes": ["Action", "Fantasy", "Open world"],
                      "game_modes": ["single", "multiplayer"], "pegi": 16,
                      "summary": "Rise, Tarnished, and become an Elden Lord in a vast dark fantasy world full of danger.",
                      "keywords": ["dark fantasy", "boss fights"]},
}
# Who owns what (and whether it's installed on the host).
LIBRARY = {
    DAD: {"steam:892970": True, "steam:962130": False, "steam:648800": True, "steam:322330": True, "steam:1245620": True,
          "steam:1551360": True},
    KID: {"steam:962130": False, "steam:648800": True, "steam:413150": True, "steam:1551360": True, "steam:1245620": True},
}


def as_umbra(user):
    return {"X-Muse-Api-Key": "umbra-key", "X-Muse-User": str(user)}


@pytest.fixture
async def umbra(db, monkeypatch):
    from test_flow import services
    from qdrant_client import QdrantClient
    from muse_schema.vectors import SealedQdrant
    from muse_testkit import FakeModel

    worker, rec, query = services()
    qd = SealedQdrant(QdrantClient(":memory:"))
    worker.ensure_collections(qd)
    rec.MS.set_qdrant(qd)
    query.set_qdrant(qd)
    sys.modules["recapi.db"]._pool = None
    sys.modules["queryapi.db"]._pool = None
    sys.modules["queryapi.embedder"].set_embedder(FakeModel())

    async def rec_call(user_id, item_type, **params):
        q = {"item_type": item_type, **{k: v for k, v in params.items() if v is not None}}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rec.app), base_url="http://rec") as c:
            r = await c.get(f"/recommendations/{user_id}", params=q)
        if r.status_code >= 400:
            raise sys.modules["queryapi.recclient"].RecUnavailable(r.text)
        return r.json()

    monkeypatch.setattr(sys.modules["queryapi.recclient"], "recommendations", rec_call)

    load_package("ingestapi", ROOT / "services" / "ingestion-api" / "app")
    ing = load_module("ingestapi.main", ROOT / "services" / "ingestion-api" / "app" / "main.py")
    sys.modules["ingestapi.db"]._pool = None
    ic = httpx.AsyncClient(transport=httpx.ASGITransport(app=ing.app), base_url="http://ing")

    t0 = datetime.now(timezone.utc) - timedelta(days=20)
    events = []
    for user, lib in LIBRARY.items():
        for sid, installed in lib.items():
            events.append({"user_id": str(user), "source": "umbra", "source_item_id": sid, "item_type": "game", "action": "cataloged",
                           "timestamp": t0.isoformat(), "metadata": {**GAMES[sid], "installed": installed,
                                                                     "dedupe_key": f"lib:{user}:{sid}:{installed}:{t0.date()}"}})

    def play(user, sid, minutes, days_ago, action="played"):
        ts = datetime.now(timezone.utc) - timedelta(days=days_ago)
        md = {**GAMES[sid], "dedupe_key": f"{action}:{user}:{sid}:{ts.isoformat()}"}
        if action == "played":
            md["minutes_played"] = minutes
        events.append({"user_id": str(user), "source": "jellyfin", "source_item_id": sid, "item_type": "game", "action": action,
                       "timestamp": ts.isoformat(), "metadata": md})

    for d, m in ((9, 120), (6, 180), (2, 150)):
        play(DAD, "steam:892970", m, d)  # Valheim, many evenings
    play(DAD, "steam:1551360", 5, 3, "skipped")  # Forza: not his thing
    play(KID, "steam:648800", 90, 2)  # Raft
    r = await ic.post("/events/batch", json={"events": events}, headers={"X-Muse-Api-Key": "umbra-key"})
    assert r.status_code == 202 and r.json()["count"] == len(events), r.text

    pool = await sys.modules["queryapi.db"].get_pool()
    model = FakeModel()
    await worker.run_once(pool, qd, model)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=query.app), base_url="http://query")
    yield {"client": client, "pool": pool, "qdrant": qd, "rec": rec}
    await client.aclose()
    await ic.aclose()
    await sys.modules["ingestapi.db"].close_pool()
    await sys.modules["queryapi.db"].close_pool()
    await sys.modules["recapi.db"].close_pool()


async def test_umbra_events_are_stored_as_umbra_with_session_weights(umbra):
    async with umbra["pool"].acquire() as conn:
        rows = await conn.fetch("SELECT source, action, action_weight FROM event WHERE user_id = $1 AND action <> 'cataloged' "
                                "ORDER BY \"timestamp\"", DAD)
    assert {r["source"] for r in rows} == {"umbra"}  # the key decides the source, not the body
    weights = [r["action_weight"] for r in rows if r["action"] == "played"]
    assert weights == pytest.approx([game_play_weight(120), game_play_weight(180), game_play_weight(150)], abs=1e-5)


async def test_umbra_recommendations_because_you_played(umbra):
    c = umbra["client"]
    r = await c.get("/v1/users/me/recommendations", params={"item_type": "game", "source": "umbra", "surface": "umbra-home"},
                    headers=as_umbra(DAD))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "multispace"
    recs = body["recommendations"]
    ids = [x["source_item_id"] for x in recs]
    assert ids and set(ids) <= set(LIBRARY[DAD])  # only his own library
    assert "steam:892970" not in ids and "steam:1551360" not in ids  # played / skipped
    assert "steam:413150" not in ids  # Stardew is the kid's, not his
    top = recs[0]
    assert top["source_item_id"] in ("steam:962130", "steam:648800", "steam:322330")  # survival, crafting, co-op
    assert top["why"][0] == "Because you played Valheim"
    assert top["because"] == {"source": "umbra", "source_item_id": "steam:892970", "title": "Valheim", "similarity": top["because"]["similarity"]}
    assert top["game_modes"] and top["certification"].startswith("PEGI") and top["installed"] in (True, False)


async def test_umbra_owned_but_not_installed(umbra):
    c = umbra["client"]
    r = await c.get("/v1/users/me/recommendations", params={"item_type": "game", "source": "umbra", "installed": "false"},
                    headers=as_umbra(DAD))
    assert r.status_code == 200, r.text
    recs = r.json()["recommendations"]
    assert [x["source_item_id"] for x in recs] == ["steam:962130"]  # Grounded: owned, not installed
    assert recs[0]["installed"] is False and "In your library, not installed yet" in recs[0]["why"]
    bad = await c.get("/v1/users/me/recommendations", params={"item_type": "track", "installed": "false"}, headers=as_umbra(DAD))
    assert bad.status_code == 400


async def test_umbra_kids_profile_pegi_ceiling(umbra):
    c = umbra["client"]
    r = await c.get("/v1/users/me/recommendations", params={"item_type": "game", "source": "umbra", "max_age": 12}, headers=as_umbra(KID))
    assert r.status_code == 200, r.text
    recs = r.json()["recommendations"]
    ids = [x["source_item_id"] for x in recs]
    assert ids and "steam:1245620" not in ids  # Elden Ring is PEGI 16
    assert set(ids) <= set(LIBRARY[KID]) - {"steam:648800"}
    assert all(within(x["certification"], 12) for x in recs)


async def test_umbra_profile_links_to_a_muse_person(umbra):
    """A family member's Umbra profile becomes a linked id on their Muse person (link code)."""
    c = umbra["client"]
    async with umbra["pool"].acquire() as conn:
        from muse_schema.storage import insert_event

        await insert_event(conn, user_id=JF, source="jellyfin", source_item_id="m1", item_type="movie", action="completed",
                           action_weight=1.0, metadata={"title": "Alien", "genres": ["horror"]})
    code = (await c.post("/v1/identity/link-codes", headers={"X-Muse-Api-Key": "jf-key", "X-Muse-User": str(JF)})).json()["code"]
    r = await c.post("/v1/identity/link", json={"code": code, "label": "Umbra: Dad"}, headers=as_umbra(DAD))
    assert r.status_code == 200, r.text
    assert r.json()["user_id"] == str(JF)
    ids = {i["id"]: i for i in r.json()["identity"]["identities"]}
    assert set(ids) == {str(JF), str(DAD)} and ids[str(DAD)]["label"] == "Umbra: Dad"
    assert ids[str(DAD)]["events_by_source"].get("umbra", 0) > 0
    assert (await c.post("/v1/identity/link", json={"code": code}, headers=as_umbra(KID))).status_code == 400  # single use
    # Umbra keeps acting with the profile's own id; it now reads the whole person.
    recs = (await c.get("/v1/users/me/recommendations", params={"item_type": "game", "source": "umbra"}, headers=as_umbra(DAD))).json()
    assert recs["canonical_user_id"] == str(JF) and recs["recommendations"][0]["why"][0] == "Because you played Valheim"
