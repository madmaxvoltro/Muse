# Umbra setup

Umbra is the household's game-streaming host (a Sunshine fork, with Moonlight clients). Like
Mono, it talks to Muse directly; there is no adapter container. Umbra sends what each family
profile plays, and reads per-profile game recommendations ("Because you played Valheim") for its
home screens. Status: implemented on the Muse side; Umbra still needs a Muse address setting.

## Identities: one Muse id per Umbra profile

Every Umbra profile needs a stable UUID as its Muse `user_id`. Either store a random UUID per
profile, or derive one (same inputs, same id, so nothing to store):

```python
from muse_schema import source_user_id
source_user_id("umbra", "<host id>", "<profile id>")   # uuid5 of "user:umbra:<host id>:<profile id>"
                                                       # in namespace 6f1b1b4a-2f2a-4b7b-9b0a-6a2c1d9e7f00
```

That id is Umbra's alone. To make it part of a family member's Muse person (so their films,
music and games share one profile), link it with the existing single-use link code flow, from
the profile's settings in Umbra:

1. The person gets a code on any of their other accounts (Mono: Settings → Muse → "Link another
   account"; an assistant: `link_account`; or `POST /v1/identity/link-codes`). Valid 15 minutes.
2. Umbra redeems it for the profile:
   ```bash
   curl -X POST $MUSE_QUERY/v1/identity/link -H 'X-Muse-Api-Key: <umbra key>' -H 'X-Muse-User: <profile uuid>' \
        -H 'content-type: application/json' -d '{"code": "K7PM-Q2XD", "label": "Umbra: Dad"}'
   ```
   Or the other way round: Umbra creates the code (`POST /v1/identity/link-codes` with the same
   headers) and shows it, and the person redeems it elsewhere.

Umbra keeps using the profile's own id in `X-Muse-User` afterwards; Muse resolves it to the
person. `DELETE /v1/identity/aliases/<profile uuid>` splits it off again.

## What Umbra sends (Ingestion API)

`POST /events/batch` (or `/events`) with `X-Muse-Api-Key: <umbra key>`. The key decides the
source: everything is stored as `source: "umbra"`. Every event: `item_type: "game"`,
`source_item_id` = the store-qualified id (`steam:1245620`, `gog:1207658924`, `epic:<id>`, or a
host-local id when there is none), `user_id` = the profile's Muse id, and the game's metadata.

| Umbra | Muse action | weight |
|---|---|---|
| every game in a profile's library, and again when its install state changes | `cataloged` (`metadata.installed`) | 0 (library fact) |
| a game left the profile's library | `removed` | -0.3 |
| a play session ended | `played` with `metadata.minutes_played` | grows with minutes: 0.05 + 0.95·(1 − e^(−min/90)), ~0.53 for an hour |
| the game was finished (credits, 100% achievement, or the person said so) | `completed` | 1.0 |
| favourited in Umbra | `favorited` (`unfavorited` takes it back) | 1.5 |
| a recommended game dismissed, or quit within a few minutes | `skipped` | -0.5 |

Metadata (send it on every event; empty fields are ignored, later values win):

| field | example | used for |
|---|---|---|
| `title` | `"Valheim"` | everything |
| `genres` | `["Adventure", "Indie", "RPG"]` | embedding, tags, genre caps |
| `themes` | `["Survival", "Open world", "Fantasy"]` | embedding, tags (`th:`) |
| `game_modes` | `["Single player", "Co-operative", "Multiplayer"]` | embedding, tags (`m:`); normalised to `single-player`, `co-op`, `multiplayer` |
| `pegi` | `16` or `"PEGI 16"` | kids profiles (`max_age`) |
| `igdb_id` | `26856` | canonical identity (`igdb:26856`), so the same game agrees across stores |
| `cover_url` | `"https://images.igdb.com/..."` | returned with recommendations |
| `summary` | IGDB summary | embedding |
| `keywords` | IGDB keywords: `["vikings", "crafting", "base building"]` | embedding, exact tags (`k:`) |
| `developers`, `year` | `["Iron Gate"]`, `2021` | embedding, tags |
| `installed` (per profile) | `true` / `false` | "owned but not installed" picks; not stored on the item |
| `minutes_played` (per session), `total_minutes` (lifetime, optional) | `95`, `1840` | taste weight; not stored on the item |
| `dedupe_key` | see below | safe re-sends |

Dedupe keys: Muse drops a second event with the same `(source, dedupe_key)`. Use one per real
fact, e.g. `session:<profile>:<session id>` for a play session and
`lib:<profile>:<game id>:<installed>:<change time>` for a library state, so a reinstall after an
uninstall is a new event (the latest library event wins).

Example:

```bash
curl -X POST $MUSE_INGEST/events/batch -H 'X-Muse-Api-Key: <umbra key>' -H 'content-type: application/json' -d '{"events": [
  {"user_id": "<profile uuid>", "source": "umbra", "source_item_id": "steam:892970", "item_type": "game", "action": "cataloged",
   "timestamp": "2026-11-26T18:00:00Z",
   "metadata": {"title": "Valheim", "genres": ["Adventure", "Indie", "RPG"], "themes": ["Survival", "Open world"],
                "game_modes": ["Single player", "Co-operative"], "pegi": 16, "igdb_id": 26856,
                "cover_url": "https://images.igdb.com/igdb/image/upload/t_cover_big/co1xyz.jpg",
                "summary": "A brutal exploration and survival game...", "keywords": ["vikings", "crafting"],
                "installed": true, "dedupe_key": "lib:<profile>:steam:892970:true:2026-11-26T18:00:00Z"}},
  {"user_id": "<profile uuid>", "source": "umbra", "source_item_id": "steam:892970", "item_type": "game", "action": "played",
   "timestamp": "2026-11-26T21:40:00Z", "device_context": {"device": "Living room TV", "device_class": "tv", "tz": "Europe/Amsterdam"},
   "metadata": {"title": "Valheim", "genres": ["Adventure", "Indie", "RPG"], "themes": ["Survival", "Open world"],
                "minutes_played": 95, "dedupe_key": "session:<profile>:8f2c..."}}
]}'
```

## What Umbra reads (Query API)

As the profile: `X-Muse-Api-Key: <umbra key>` + `X-Muse-User: <profile uuid>` (or a personal
token). `me` is the profile's person.

```bash
# "Recommended for you" / "Because you played X": games in this profile's Umbra library, not played yet
curl -H "$UMBRA" "$MUSE_QUERY/v1/users/me/recommendations?item_type=game&source=umbra&limit=20&surface=umbra-home"
# "In your library, not installed": owned but not installed
curl -H "$UMBRA" "$MUSE_QUERY/v1/users/me/recommendations?item_type=game&source=umbra&installed=false&limit=10&surface=umbra-install"
# kids profile
curl -H "$UMBRA" "$MUSE_QUERY/v1/users/me/recommendations?item_type=game&source=umbra&max_age=12"
```

Parameters that matter for games: `source=umbra` (only games in this person's Umbra library;
games are always limited to the person's own library), `installed` (`true`: only installed,
`false`: owned but not installed), `max_age` (PEGI ceiling; `allow_unrated=true` also shows
games without a PEGI rating), `surface` (separate rotation and impression stats per row), `tz`.

Each recommendation:

```json
{"source": "umbra", "source_item_id": "steam:962130", "title": "Grounded", "genres": ["Adventure", "Indie"],
 "score": 0.41, "confidence": 0.62, "explore": false, "certification": "PEGI 12",
 "cover_url": "...", "game_modes": ["single-player", "co-op"], "themes": ["Survival", "Open world"], "installed": false,
 "because": {"source": "umbra", "source_item_id": "steam:892970", "title": "Valheim", "similarity": 0.71},
 "why": ["Because you played Valheim", "Very close to what you enjoy", "In your library, not installed yet"],
 "explanation": {"similarity": 0.16, "anchor_sim": 0.085, "...": 0}, "generators": ["because:umbra:steam:892970", "library", "taste"]}
```

Building rows: show `why[0]` under each game; group by `because.source_item_id` for one
"Because you played <because.title>" row per anchor (Muse uses the person's most-played recent
games as anchors). Muse logs what it showed (`request_id`); a later play, favourite or skip of a
shown game is how it learns which picks worked.

The Recommendation API answers the same on `GET /recommendations/{profile uuid}?item_type=game&source=umbra&installed=false`
with a read key, if Umbra's server is trusted with one.

## Configure

Muse `.env` / `secrets/adapter_keys`: add `umbra:<key>` to `MUSE_ADAPTER_KEYS` (generate with
`openssl rand -hex 32`).

Umbra (once it has the setting): the Muse Ingestion URL (`http://<muse>:8771`), the Query URL
(`http://<muse>:8772`) and the key.

## Verify

```bash
docker compose exec postgres psql -U muse -d muse -c \
  "SELECT action, count(*), round(avg(action_weight)::numeric, 2) FROM event WHERE source = 'umbra' GROUP BY 1;"
```

## How games are understood

- **Text**: title, genres, themes, game modes, summary, keywords and developers are embedded
  (the multi-space engine's `content_items`; the taste engine's canonical document reads
  "Valheim. Video game. Genres: ... Themes: ... Game modes: ... Keywords: ...").
- **Tags**: IGDB-style keywords as `k:`, themes `th:`, modes `m:`, genres `g:`.
- **Identity**: `igdb:<id>` when known, else `game:steam:<appid>` (or another store), so two
  profiles that own the same Steam game, or a game in two stores, are one title.
- **Taste**: playtime is the evidence (sessions summed, or `total_minutes`), saturating at around
  8 hours; finishing adds to it; a few minutes and never again is a mild no; a skip is a no.
- **Library**: per person, from the latest `cataloged` / `removed` / `played` per game.
