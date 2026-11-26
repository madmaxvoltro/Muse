"""Deterministic Qdrant point IDs, shared by the embedding worker (which writes
points) and the recommendation API (which reads them) so both always agree on
where a given item/user-taste vector lives without a lookup table.
"""

import uuid

_NAMESPACE = uuid.UUID("6f1b1b4a-2f2a-4b7b-9b0a-6a2c1d9e7f00")


def content_point_id(source: str, source_item_id: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"content:{source}:{source_item_id}"))


def taste_point_id(user_id: str, item_type: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, f"taste:{user_id}:{item_type}"))


def canon_point_id(canon_key: str) -> str:
    """Qdrant point for a canonical item (see muse_taste.canon): one point per real-world title,
    however many sources (Jellyfin, Letterboxd, Netflix, TMDB...) mention it."""
    return str(uuid.uuid5(_NAMESPACE, f"canon:{canon_key}"))


def source_user_id(source: str, *parts: str) -> str:
    """A stable Muse user id for an account in another system that has no UUID of its own, e.g.
    an Umbra family profile: source_user_id("umbra", "<host id>", "<profile id>"). The same
    inputs always give the same id, so the source can derive it instead of storing it; link it
    to the person's other ids with a link code (POST /v1/identity/link, docs/api/README.md)."""
    return str(uuid.uuid5(_NAMESPACE, "user:" + ":".join([source, *map(str, parts)])))
