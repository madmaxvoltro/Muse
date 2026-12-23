"""What the digger remembers, in one SQLite file: jobs, which wanted items they serve, bytes
downloaded, and reports Muse hasn't received yet. A restart picks up where it left off."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS job (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL UNIQUE,           -- album:<release group> | track:<...> | the wanted item's own
    kind        TEXT NOT NULL,                  -- release | recording | artist
    artist      TEXT NOT NULL,
    title       TEXT,
    mbid        TEXT,
    artist_mbid TEXT,
    origin      TEXT NOT NULL,
    priority    REAL NOT NULL,
    state       TEXT NOT NULL DEFAULT 'queued', -- queued | downloading | uploading | done | failed
    album       TEXT,                           -- json: the track list being looked for
    candidates  TEXT NOT NULL DEFAULT '[]',     -- json: peers still to try, best first (the first = current)
    batch       TEXT,
    seen        TEXT NOT NULL DEFAULT '{}',     -- json: transfer id -> bytes already counted
    trouble     INTEGER NOT NULL DEFAULT 0,     -- polls in a row with a failed transfer
    progress_at REAL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    next_try    REAL NOT NULL DEFAULT 0,
    size        INTEGER NOT NULL DEFAULT 0,
    note        TEXT,
    updated     REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS job_wanted (wanted_id TEXT PRIMARY KEY, job_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS traffic (at REAL NOT NULL, bytes INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS traffic_at ON traffic (at);
CREATE TABLE IF NOT EXISTS report (wanted_id TEXT PRIMARY KEY, status TEXT NOT NULL, external_id TEXT);
"""
JSON = ("album", "candidates", "seen")
DAY = 86400


class Store:
    def __init__(self, path: Path | str) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    # jobs

    @staticmethod
    def _open(r: sqlite3.Row | None) -> dict | None:
        if r is None:
            return None
        d = dict(r)
        for k in JSON:
            d[k] = json.loads(d[k]) if d[k] else None
        return d

    def job(self, job_id: int) -> dict | None:
        return self._open(self.db.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone())

    def by_key(self, key: str) -> dict | None:
        return self._open(self.db.execute("SELECT * FROM job WHERE key=?", (key,)).fetchone())

    def by_wanted(self, wanted_id: str) -> dict | None:
        return self._open(self.db.execute(
            "SELECT j.* FROM job j JOIN job_wanted w ON w.job_id=j.id WHERE w.wanted_id=?", (wanted_id,)).fetchone())

    def jobs(self, *states: str) -> list[dict]:
        marks = ",".join("?" * len(states))
        return [self._open(r) for r in self.db.execute(f"SELECT * FROM job WHERE state IN ({marks}) ORDER BY id", states)]

    def next_queued(self, now: float) -> dict | None:
        return self._open(self.db.execute(
            "SELECT * FROM job WHERE state='queued' AND next_try<=? ORDER BY priority DESC, attempts, id LIMIT 1", (now,)).fetchone())

    def add(self, **cols: Any) -> dict:
        cur = self.db.execute(f"INSERT INTO job ({','.join(cols)}, updated) VALUES ({','.join('?' * len(cols))}, ?)",
                              (*cols.values(), time.time()))
        return self.job(cur.lastrowid)

    def update(self, job: dict, **cols: Any) -> None:
        job.update(cols)
        values = [json.dumps(v) if k in JSON and v is not None else v for k, v in cols.items()]
        self.db.execute(f"UPDATE job SET {','.join(f'{k}=?' for k in cols)}, updated=? WHERE id=?", (*values, time.time(), job["id"]))

    def delete(self, job_id: int) -> None:
        self.db.execute("DELETE FROM job_wanted WHERE job_id=?", (job_id,))
        self.db.execute("DELETE FROM job WHERE id=?", (job_id,))

    # wanted items

    def link(self, wanted_id: str, job_id: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO job_wanted (wanted_id, job_id) VALUES (?,?)", (wanted_id, job_id))

    def move_links(self, old: int, new: int) -> None:
        self.db.execute("UPDATE job_wanted SET job_id=? WHERE job_id=?", (new, old))

    def unlink(self, wanted_id: str) -> None:
        self.db.execute("DELETE FROM job_wanted WHERE wanted_id=?", (wanted_id,))

    def wanted_ids(self, job_id: int) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT wanted_id FROM job_wanted WHERE job_id=? ORDER BY wanted_id", (job_id,))]

    # reports to Muse: the newest status per item wins

    def report(self, job: dict, status: str) -> None:
        for wid in self.wanted_ids(job["id"]):
            self.db.execute("INSERT OR REPLACE INTO report VALUES (?,?,?)", (wid, status, f"digger:{job['id']}"))

    def reports(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM report").fetchall()

    def reported(self, r: sqlite3.Row) -> None:
        self.db.execute("DELETE FROM report WHERE wanted_id=? AND status=?", (r["wanted_id"], r["status"]))

    # bytes

    def add_traffic(self, n: int, now: float | None = None) -> None:
        if n > 0:
            self.db.execute("INSERT INTO traffic VALUES (?,?)", (now or time.time(), n))

    def used_today(self, now: float | None = None) -> int:
        """Bytes in the last 24 hours (rolling, so midnight never allows two days' worth at once)."""
        return self.db.execute("SELECT COALESCE(SUM(bytes),0) FROM traffic WHERE at>?", ((now or time.time()) - DAY,)).fetchone()[0]

    def reserved(self) -> int:
        """What running downloads may still fetch."""
        return sum(max(0, j["size"] - sum(j["seen"].values())) for j in self.jobs("downloading"))

    def kept(self) -> int:
        return self.db.execute("SELECT COALESCE(SUM(size),0) FROM job WHERE state IN ('done','uploading','downloading')").fetchone()[0]
