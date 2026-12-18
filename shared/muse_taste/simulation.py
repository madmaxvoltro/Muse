"""A synthetic world where the *truth* is known, for judging recommenders on satisfaction
rather than on consumption.

The offline evaluator (evaluate.py) has to treat "went on to finish it" as "liked it",
because on real data that is all there is. That is exactly the assumption under test
(docs/research/MATHEMATICAL_AUDIT.md, M1). Here every person has a latent utility for every
title, and behaviour is generated *from* it, with the distortions real behaviour has:

* limited awareness: people choose among the few titles they happen to come across
  (a browse set), weighted by popularity, so what they consume is a biased sample;
* curiosity: sometimes they pick something unfamiliar at random;
* consumption is not enjoyment: finishing depends on utility *plus* a personal completion
  bias (completionists finish what they don't like);
* ratings are sparse and missing not at random: strong feelings get rated more often
  (Marlin & Zemel, RecSys 2009);
* taste is not static: drifting genre affinities, temporary obsessions.

Utility of title i for person u at time t:

    u(i, t) = theta_u,g(i)(t) + phi_u . z_i + Q * q_i + eps_ui

theta: genre affinity (time-varying); z_i: latent attributes ("cerebral", "dark", "fast")
that cut across genres and are visible in the embedding, as tone descriptors are in Muse's
documents; phi: how the person feels about them; q: quality; eps: idiosyncratic taste.
P(like) = sigmoid(SLOPE * (u - 0.5)).

Everything is deterministic given a seed. Nothing here is real user data.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import numpy as np

from .signals import SignalEvent

NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)
GENRES = ("crime", "anim", "horror", "docu", "romcom", "scifi", "drama", "western")
ATTRIBUTES = ("cerebral", "dark", "fast")
LIKE_UTILITY = 0.5
SLOPE = 3.0
QUALITY_WEIGHT = 0.25
PICKINESS = 0.6  # global offset: most of a catalog is not for any one person


def sigmoid(x):
    return 1.0 / (1.0 + np.exp(-x))


@dataclass
class World:
    vectors: dict[str, np.ndarray]
    genre_of: dict[str, int]
    attrs: dict[str, np.ndarray]
    quality: dict[str, float]
    popularity: dict[str, float]
    catalog: dict[str, dict]
    tags: dict[str, list[str]]
    keys: list[str]
    center: np.ndarray

    def matrix(self, keys: list[str] | None = None) -> np.ndarray:
        return np.stack([self.vectors[k] for k in (keys or self.keys)])


def make_world(seed: int = 11, d: int = 48, per_genre: int = 80, attr_strength: float = 0.75, noise: float = 0.85) -> World:
    rng = np.random.default_rng(seed)
    G, L = len(GENRES), len(ATTRIBUTES)
    centers = rng.standard_normal((G, d))
    centers /= np.linalg.norm(centers, axis=1, keepdims=True)
    adir = rng.standard_normal((L, d))
    adir /= np.linalg.norm(adir, axis=1, keepdims=True)
    vectors, genre_of, attrs, quality, popularity, catalog, tags = {}, {}, {}, {}, {}, {}, {}
    for g in range(G):
        for j in range(per_genre):
            key = f"sim:{GENRES[g]}:{j}"
            z = rng.standard_normal(L)
            n = rng.standard_normal(d)
            v = centers[g] + attr_strength * (z @ adir) / math.sqrt(L) + noise * n / np.linalg.norm(n)
            vectors[key] = v / np.linalg.norm(v)
            q = float(rng.standard_normal())
            genre_of[key], attrs[key], quality[key] = g, z, q
            popularity[key] = float(np.exp(0.8 * q + rng.standard_normal()))
            t = [f"g:{GENRES[g]}", f"d:{GENRES[g]}-dir-{j % 10}", f"k:{GENRES[g]}-kw-{j % 7}"]
            for name, val in zip(ATTRIBUTES, z):
                if val > 1.0:
                    t.append(f"t:{name}")
            tags[key] = t
            votes = 200 + 3000 * popularity[key]
            catalog[key] = {"item_type": "movie", "domain": "video", "vote_average": float(np.clip(6.6 + 0.8 * q + 0.3 * rng.standard_normal(), 1, 10)),
                            "vote_count": votes, "collection_id": None, "year": 1990 + j % 35}
    keys = list(vectors)
    center = np.mean(np.stack([vectors[k] for k in keys]), axis=0)
    return World(vectors, genre_of, attrs, quality, popularity, catalog, tags, keys, center)


# ---- people --------------------------------------------------------------------------------


@dataclass
class Persona:
    name: str
    theta: np.ndarray  # genre affinity at the start
    phi: np.ndarray  # attribute preference
    theta_end: np.ndarray | None = None  # drift target (linear over the history)
    obsession: tuple[int, float, float] | None = None  # (genre, start day, length in days)
    sessions: int = 80  # consumptions over the history
    curiosity: float = 0.08  # chance a pick is random
    completion_bias: float = 0.0  # >0: finishes things they don't enjoy
    rate_prob: float = 0.3
    idio_sd: float = 0.3
    eps: dict[str, float] = field(default_factory=dict)  # idiosyncratic: local "pet niches" + pure noise

    def theta_at(self, frac: float, day: float) -> np.ndarray:
        th = self.theta if self.theta_end is None else (1 - frac) * self.theta + frac * self.theta_end
        if self.obsession is not None:
            g, start, length = self.obsession
            if start <= day <= start + length:
                th = th.copy()
                th[int(g)] += 1.6
        return th


HISTORY_DAYS = 400.0


def utility(world: World, p: Persona, keys: list[str], day: float = HISTORY_DAYS) -> np.ndarray:
    frac = float(np.clip(day / HISTORY_DAYS, 0, 1))
    th = p.theta_at(frac, day)
    g = np.array([world.genre_of[k] for k in keys])
    z = np.stack([world.attrs[k] for k in keys])
    q = np.array([world.quality[k] for k in keys])
    e = np.array([p.eps[k] for k in keys])
    return th[g] + z @ p.phi + QUALITY_WEIGHT * q + e


def p_like(world: World, p: Persona, keys: list[str], day: float = HISTORY_DAYS) -> np.ndarray:
    return sigmoid(SLOPE * (utility(world, p, keys, day) - LIKE_UTILITY))


ARCHETYPES = (
    "consistent", "diverse", "changing", "sparse", "heavy", "niche", "contradictory",
    "obsession", "overlapping", "explorer", "completionist",
)


def persona(world: World, archetype: str, seed: int) -> Persona:
    """The person types the research brief asks for (docs/research/EXPERIMENTS.md)."""
    rng = np.random.default_rng(10_000 + seed * 131 + ARCHETYPES.index(archetype))
    G, L = len(GENRES), len(ATTRIBUTES)
    theta = rng.normal(-0.7, 0.25, G)
    phi = rng.normal(0.0, 0.15, L)
    order = rng.permutation(G)
    kw: dict = {}
    if archetype == "consistent":
        theta[order[0]] = 1.3
        theta[order[1]] = 0.9
    elif archetype == "diverse":
        for g in order[:5]:
            theta[g] = rng.uniform(0.7, 1.2)
        kw["curiosity"] = 0.15
    elif archetype == "changing":
        theta[order[0]] = 1.3
        theta[order[1]] = 0.8
        end = theta.copy()
        end[order[0]] = -0.6
        end[order[2]] = 1.4
        kw["theta_end"] = end
    elif archetype == "sparse":
        theta[order[0]] = 1.2
        theta[order[1]] = 0.9
        kw["sessions"] = 14
    elif archetype == "heavy":
        theta[order[0]] = 1.2
        theta[order[1]] = 1.0
        theta[order[2]] = 0.7
        kw["sessions"] = 260
    elif archetype == "niche":
        theta[:] = rng.normal(-1.0, 0.2, G)
        theta[order[0]] = 1.0
        phi[1] = 0.9  # only the dark corner of one genre
    elif archetype == "contradictory":
        theta[order[0]] = 1.2
        theta[order[1]] = 0.9
        phi[0] = -0.9  # loves the genres, can't stand the cerebral ones within them
        kw["completion_bias"] = 0.8
    elif archetype == "obsession":
        theta[order[0]] = 1.2
        theta[order[1]] = 0.8
        kw["obsession"] = (int(order[3]), 300.0, 45.0)
    elif archetype == "overlapping":
        # The brief's example: many genres liked mildly, *because* they are cerebral.
        theta = rng.normal(-0.2, 0.2, G)
        phi[0] = 1.0
    elif archetype == "explorer":
        theta[order[0]] = 1.1
        theta[order[1]] = 0.9
        theta[order[2]] = 0.6
        kw["curiosity"] = 0.35
    elif archetype == "completionist":
        theta[order[0]] = 1.2
        theta[order[1]] = 0.7
        kw["completion_bias"] = 2.5
        kw["rate_prob"] = 0.45
    theta = theta - PICKINESS
    if kw.get("theta_end") is not None:
        kw["theta_end"] = kw["theta_end"] - PICKINESS
    p = Persona(name=f"{archetype}-{seed}", theta=theta, phi=phi, **kw)
    # Idiosyncratic taste: a few local "pet niches" (smooth in content space: the embedding can
    # see them, but only nearby) plus unpredictable noise.
    X = world.matrix()
    bumps = X[rng.choice(len(world.keys), 4, replace=False)]
    amp = rng.choice([-1.0, 1.0], 4) * rng.uniform(0.4, 0.8, 4)
    local = (np.exp(-(1.0 - X @ bumps.T) / 0.35) * amp[None, :]).sum(1)
    noise = rng.normal(0.0, p.idio_sd, len(world.keys))
    p.eps = {k: float(a + b) for k, a, b in zip(world.keys, local, noise)}
    return p


# ---- behaviour ----------------------------------------------------------------------------------


def _at(day: float) -> datetime:
    return NOW - timedelta(days=HISTORY_DAYS - day)


def consume(world: World, p: Persona, key: str, day: float, rng: np.random.Generator, source: str = "jellyfin",
            extra_bias: float = 0.0) -> list[SignalEvent]:
    """What the adapters would record when this person starts this title. `extra_bias` raises
    the chance of finishing regardless of liking (used for titles taken from a recommendation:
    people persist with what was suggested to them, the anchoring/trust effect)."""
    u = float(utility(world, p, [key], day)[0])
    ts = _at(day)
    evs: list[SignalEvent] = []
    p_complete = float(sigmoid(2.5 * u + p.completion_bias + extra_bias - 0.3))
    if rng.random() < p_complete:
        for prog in (12, 40, 75):
            evs.append(SignalEvent(key, "movie", "played", 0.3, ts - timedelta(minutes=100 - prog), source, progress_pct=prog))
        evs.append(SignalEvent(key, "movie", "completed", 1.0, ts, source, progress_pct=100))
    else:
        stop = float(rng.uniform(4, 55))
        evs.append(SignalEvent(key, "movie", "played", 0.3, ts, source, progress_pct=stop))
    # Ratings: sparse, missing not at random (strong feelings get rated more).
    ur = u + float(rng.normal(0, 0.25))
    if rng.random() < p.rate_prob * min(1.0, 0.35 + 0.45 * abs(ur)):
        value = 2 if ur > 1.4 else 1 if ur > 0.5 else -1 if ur < -0.1 else 0
        if value:
            evs.append(SignalEvent(key, "movie", "rated", float(value), ts + timedelta(hours=1), source, metadata={"value": value}))
    return evs


def organic_pick(world: World, p: Persona, day: float, seen: set[str], rng: np.random.Generator, browse: int = 40, tau: float = 0.45) -> str | None:
    pool = [k for k in world.keys if k not in seen]
    if not pool:
        return None
    if rng.random() < p.curiosity:
        return pool[int(rng.integers(len(pool)))]
    pop = np.array([world.popularity[k] for k in pool])
    idx = rng.choice(len(pool), size=min(browse, len(pool)), replace=False, p=pop / pop.sum())
    cand = [pool[i] for i in idx]
    u = utility(world, p, cand, day)
    logits = u / tau
    w = np.exp(logits - logits.max())
    return cand[int(rng.choice(len(cand), p=w / w.sum()))]


def history(world: World, p: Persona, seed: int, days: float = HISTORY_DAYS) -> tuple[list[SignalEvent], list[tuple[float, str]]]:
    """Organic consumption over `days` (no recommender). Returns events and (day, key) picks."""
    rng = np.random.default_rng(seed)
    events: list[SignalEvent] = []
    picks: list[tuple[float, str]] = []
    seen: set[str] = set()
    for s in range(p.sessions):
        day = (s + 1) / (p.sessions + 1) * days
        k = organic_pick(world, p, day, seen, rng)
        if k is None:
            break
        seen.add(k)
        picks.append((day, k))
        events += consume(world, p, k, day, rng)
    events.sort(key=lambda e: e.timestamp)
    return events, picks


def examination(position: int, eta: float = 0.7) -> float:
    return (1.0 / (1.0 + position)) ** eta


def respond(world: World, p: Persona, shown: list[str], day: float, rng: np.random.Generator, min_utility: float = 0.0) -> str | None:
    """A person scanning a row: each title is examined with a position-dependent probability
    (the bias learn.py corrects for); of the examined ones they take the most appealing,
    if anything is appealing enough."""
    looked = [k for j, k in enumerate(shown) if rng.random() < examination(j)]
    if not looked:
        return None
    u = utility(world, p, looked, day) + rng.gumbel(0, 0.3, len(looked))
    best = int(np.argmax(u))
    return looked[best] if u[best] > min_utility else None
