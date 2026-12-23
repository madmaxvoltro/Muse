"""The digger end to end against fakes: slskd, Muse, MusicBrainz and Mono as mock HTTP
transports with their real response shapes, S3 in memory, real files on disk."""

from __future__ import annotations

import io
import json
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import unquote

import httpx
import numpy as np
import pytest
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "digger"))
from digger import audio, clients, inbox as I, match, worker as W  # noqa: E402
from digger.config import ImportSettings, MuseSettings, RunSettings, S3Settings  # noqa: E402
from digger.importer import Importer, Mono  # noqa: E402
from digger.store import Store  # noqa: E402

real_check = audio.check
RG = "aaaaaaaa-0000-4000-8000-000000000001"
SONGS = [("Opening", 200), ("The Second One", 180), ("Closing Time", 240)]


def flac(seconds: int, size: int) -> bytes:
    """A FLAC header that says `seconds` of 44.1/16 stereo, padded to `size` bytes."""
    info = (4096).to_bytes(2, "big") * 2 + bytes(6)
    info += ((44100 << 44) | (1 << 41) | (15 << 36) | (seconds * 44100)).to_bytes(8, "big") + bytes(16)
    pad = 4096  # room for tags
    head = b"fLaC" + b"\x00" + len(info).to_bytes(3, "big") + info + b"\x81" + pad.to_bytes(3, "big") + bytes(pad)
    return head + b"\xff\xf8" + bytes(size - len(head) - 2)


def peer(name: str, folder: str, *, size: int = 20_000, ext: str = "flac", songs=SONGS, **kw) -> dict:
    files = [{"filename": f"@@x\\Music\\{folder}\\{i:02d} - {t}.{ext}", "size": size + i, "length": s, "bitRate": kw.get("kbps")}
             for i, (t, s) in enumerate(songs, 1)]
    return {"username": name, "hasFreeUploadSlot": kw.get("free", True), "queueLength": kw.get("queue", 0),
            "uploadSpeed": kw.get("speed", 1_000_000), "files": files, "lockedFiles": []}


def wanted(**kw) -> dict:
    return {"id": str(uuid.uuid4()), "kind": "release", "mbid": RG, "artist_mbid": None, "artist": "The Band", "title": "Great Album",
            "release_date": None, "score": 0.6, "origin": "new_release", **kw}


class World:
    """Everything around the digger."""

    def __init__(self, tmp: Path) -> None:
        self.downloads = tmp / "dl"
        self.downloads.mkdir()
        self.logged_in, self.peers, self.batches, self.searches = True, [], {}, []
        self.refuse: set[str] = set()
        self.files: dict[tuple[str, str], bytes] = {}
        self.wanted, self.reports, self.muse_up = [], [], True
        self.objects: dict[str, bytes] = {}
        self.s3_up = True
        self.cancelled: list[tuple[str, bool]] = []  # transfer id, also removed from slskd's list
        self.queue, self.remove = None, set()  # the queue page: what it got, titles someone removed
        self.library: list[dict] = []
        self.mono_rejects = False

    # slskd
    def slskd(self, r: httpx.Request) -> httpx.Response:
        assert r.headers["X-API-Key"] == "k"
        path, j = r.url.path.removeprefix("/api/v0"), httpx.Response
        if path == "/application":
            return j(200, json={"version": {"current": "0.26.2"}, "server": {"isLoggedIn": self.logged_in}})
        if path == "/searches":
            self.searches.append(json.loads(r.content)["searchText"])
            return j(200, json={"id": "s"})
        if path.endswith("/responses"):
            return j(200, json=self.peers)
        if path.startswith("/searches/"):
            return j(204) if r.method == "DELETE" else j(200, json={"isComplete": True})
        if path == "/transfers/downloads/batches":
            b = json.loads(r.content)
            if b["username"] in self.refuse:
                return j(404, json="offline")
            assert b["options"]["destination"] == b["id"]
            self.batches[b["id"]] = {"user": b["username"], "transfers": [
                {"id": str(uuid.uuid4()), "filename": f["filename"], "size": f["size"], "state": "Queued, Remotely", "bytesTransferred": 0}
                for f in b["files"]]}
            return j(201, json={})
        if path.startswith("/transfers/downloads/batches/"):
            b = self.batches.get(path.rsplit("/", 1)[1])
            return j(200, json={"transfers": b["transfers"]}) if b else j(404)
        if r.method == "DELETE":
            self.cancelled.append((path.rsplit("/", 1)[1], r.url.params.get("remove") == "true"))
            return j(204)
        raise AssertionError(path)

    def deliver(self, batch: str, content=None) -> None:
        b = self.batches[batch]
        for t in b["transfers"]:
            name = t["filename"].rsplit("\\", 1)[1]
            length = next(s for x, s in SONGS if x in name)
            p = self.downloads / batch / name
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(content(length, t["size"]) if content else flac(length, t["size"]))
            t.update(state="Completed, Succeeded", bytesTransferred=t["size"])

    # Muse
    def muse(self, r: httpx.Request) -> httpx.Response:
        if not self.muse_up:
            raise httpx.ConnectError("down")
        assert r.headers["X-Muse-Digger-Key"] == "mk"
        if r.method == "GET":
            return httpx.Response(200, json={"wanted": self.wanted})
        body = json.loads(r.content)
        if r.url.path == "/v1/digger/queue":
            self.queue = body
            return httpx.Response(200, json={"cancel": [j["id"] for j in body["jobs"] if j["title"] in self.remove]})
        wid = r.url.path.rsplit("/", 1)[1]
        self.reports.append((wid, body["status"]))
        if body["status"] != "wanted":
            self.wanted = [w for w in self.wanted if w["id"] != wid]
        return httpx.Response(200, json={})

    # MusicBrainz
    def mb(self, r: httpx.Request) -> httpx.Response:
        p, q = r.url.path, r.url.params
        if r.url.host == "coverartarchive.org":
            return httpx.Response(200, content=b"\xff\xd8jpeg", headers={"content-type": "image/jpeg"})
        if p.endswith("/recording"):
            return httpx.Response(200, json={"recordings": [{"score": 100, "releases": [
                {"status": "Official", "date": "2001", "release-group": {"id": "single", "title": "Opening", "primary-type": "Single"}},
                {"status": "Official", "date": "2002", "release-group": {"id": RG, "title": "Great Album", "primary-type": "Album"}},
                {"status": "Official", "date": "1999", "release-group": {"id": "best-of", "primary-type": "Album", "secondary-types": ["Compilation"]}},
            ]}]})
        if p.endswith("/release") and q["release-group"] == RG:
            credit = [{"name": "The Band", "joinphrase": ""}]

            def edition(songs, when):
                return {"title": "Great Album", "date": when, "artist-credit": credit, "release-group": {"title": "Great Album", "first-release-date": "2002-05-01"},
                        "media": [{"position": 1, "format": "CD", "tracks": [
                            {"position": i, "title": t, "length": s * 1000, "artist-credit": credit} for i, (t, s) in enumerate(songs, 1)]}]}
            return httpx.Response(200, json={"releases": [edition(SONGS + [("Bonus", 100)], "2001"), edition(SONGS, "2003"), edition(SONGS, "2002")]})
        return httpx.Response(200, json={"releases": [], "release-groups": []})

    # Mono
    def mono(self, r: httpx.Request) -> httpx.Response:
        assert r.headers["Authorization"] == "Bearer admin"
        if r.method == "GET":
            return httpx.Response(200, json={"tracks": self.library})
        if self.mono_rejects:
            return httpx.Response(422, json={"detail": "no"})
        body = r.read().decode("latin-1")
        form = {k: body.split(f'name="{k}"\r\n\r\n')[1].split("\r\n")[0] for k in ("title", "artist", "album", "track_no")}
        self.library.append({"title": form["title"], "artist": form["artist"], "duration": 1.0, "album": form["album"], "no": form["track_no"],
                             "cover": 'name="cover"' in body})
        return httpx.Response(200, json={"id": "x"})

    # boto3's S3 client
    def _up(self):
        if not self.s3_up:
            raise OSError("S3 down")

    def upload_file(self, path, bucket, key):
        self._up()
        self.objects[key] = Path(path).read_bytes()

    def put_object(self, Bucket, Key, Body, **_):
        self._up()
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def download_file(self, bucket, key, dest):
        Path(dest).write_bytes(self.objects[key])

    def list_objects_v2(self, Bucket, Prefix):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)], "IsTruncated": False}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)

    def copy_object(self, Bucket, Key, CopySource):
        self.objects[Key] = self.objects[CopySource["Key"]]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "check", lambda p: "ok")  # the fake files are a header and zeros
    return World(tmp_path)


@pytest.fixture
def make(world, tmp_path):
    def build(**kw) -> W.Worker:
        cfg = RunSettings(slskd_url="http://slskd", slskd_key="k", downloads=world.downloads, state=tmp_path, search_gap=0, search_seconds=1,
                          sync_seconds=0, **{"min_free_bytes": 0, **kw})
        s3 = S3Settings(bucket="b", prefix="inbox/")
        return W.Worker(cfg, Store(tmp_path / "d.db"), clients.Slskd("http://slskd", "k", httpx.MockTransport(world.slskd)),
                        clients.Muse(MuseSettings(url="http://muse", key="mk", ca=""), httpx.MockTransport(world.muse)),
                        clients.MusicBrainz(transport=httpx.MockTransport(world.mb), gap=0), I.Inbox(s3, world))
    return build


@pytest.fixture
def importer(world, tmp_path):
    return Importer(ImportSettings(mono_url="http://mono", mono_token="admin", tmp=tmp_path), I.Inbox(S3Settings(bucket="b", prefix="inbox/"), world),
                    Mono("http://mono", "admin", httpx.MockTransport(world.mono)),
                    clients.Muse(MuseSettings(url="http://muse", key="mk", ca=""), httpx.MockTransport(world.muse)))


def only(world) -> str:
    assert len(world.batches) == 1
    return next(iter(world.batches))


# --- the whole way ---


def test_from_wanted_list_to_mono(world, make, importer):
    w = wanted()
    world.wanted, world.peers = [w], [peer("anna", "The Band - Great Album (2002)")]
    d = make()
    d.tick()
    assert world.searches == ["The Band Great Album"]
    batch = only(world)
    d.tick()
    assert world.reports == [(w["id"], "grabbed")] and not world.objects
    world.deliver(batch)
    d.tick()
    names = {k.split("/")[2] for k in world.objects}
    assert names == {"01-01.flac", "01-02.flac", "01-03.flac", "cover.jpg", "manifest.json"}
    assert not (world.downloads / batch).exists()  # nothing stays behind on the download server
    assert d.store.used_today() == 60_006

    importer.once()
    assert [(s["title"], s["album"], s["no"]) for s in world.library] == [(t, "Great Album", str(i)) for i, (t, _) in enumerate(SONGS, 1)]
    assert [s["cover"] for s in world.library] == [True, False, False]
    assert world.reports[-1] == (w["id"], "in_library") and not world.objects


def test_files_get_musicbrainz_tags(world, make):
    world.wanted, world.peers = [wanted()], [peer("anna", "x Great Album")]
    d = make()
    d.tick()
    world.deliver(only(world))
    d.tick()
    import mutagen

    data = next(v for k, v in world.objects.items() if k.endswith("01-02.flac"))
    f = mutagen.File(io.BytesIO(data))
    assert f["title"] == ["The Second One"] and f["albumartist"] == ["The Band"] and f["date"] == ["2002"] and f["tracknumber"] == ["2"]


def test_discovery_gets_the_studio_album_and_wishlist_only_the_song(world, make):
    a = wanted(kind="recording", mbid=None, title="Opening", origin="discovery")
    b = wanted(kind="recording", mbid=None, title="Opening", origin="wishlist")
    world.wanted, world.peers = [a, b], [peer("anna", "The Band - Great Album")]
    d = make()
    # the same song asked for in two ways is one job; the first one decides
    d.sync()
    assert len(d.store.jobs("queued")) == 1
    d.start_next()
    assert len(world.batches[only(world)]["transfers"]) == 3

    world.batches.clear()
    world.wanted = [wanted(kind="recording", mbid=None, title="Closing Time", origin="wishlist")]
    d.sync()
    d.start_next()
    assert [t["filename"][-16:] for t in world.batches[only(world)]["transfers"]] == ["Closing Time.flac"[-16:]]


def test_a_requested_song_brings_its_album(world, make):
    world.wanted, world.peers = [wanted(kind="recording", mbid=None, title="Opening", origin="user")], [peer("anna", "The Band - Great Album")]
    d = make()
    d.tick()
    assert len(world.batches[only(world)]["transfers"]) == 3


def test_a_requested_song_comes_alone_when_nobody_has_the_album(world, make):
    w = wanted(kind="recording", mbid=None, title="Opening", origin="user")
    world.wanted, world.peers = [w], [peer("anna", "The Band - X", songs=SONGS[:1])]
    d = make()
    d.tick()
    (job,) = d.store.jobs("queued")
    assert not world.batches and job["kind"] == "release"  # first another try for the album
    d.store.update(job, next_try=0)
    d.start_next(), d.start_next()
    assert len(world.batches[only(world)]["transfers"]) == 1
    (job,) = d.store.jobs("downloading")
    assert (job["kind"], job["title"], d.store.wanted_ids(job["id"])) == ("recording", "Opening", [w["id"]])


def test_a_single_song_must_have_the_right_length(world, make, monkeypatch):
    monkeypatch.setattr(clients.MusicBrainz, "length_of", lambda self, a, t: 200)
    world.wanted = [wanted(kind="recording", mbid=None, title="Opening", origin="wishlist")]
    world.peers = [peer("wrong", "The Band - X", songs=[("Opening", 260)], speed=10**7), peer("right", "The Band - X", songs=[("Opening", 201)])]
    d = make()
    d.tick()
    assert world.batches[only(world)]["user"] == "right"


def test_song_length_comes_from_the_most_released_version():
    def answer(r):
        return httpx.Response(200, json={"recordings": [
            {"title": "Opening", "length": 90_000, "releases": [{}]}, {"title": "Opening", "length": 200_400, "releases": [{}] * 5},
            {"title": "Opening (live)", "length": 300_000, "releases": [{}] * 9}]})
    assert clients.MusicBrainz(transport=httpx.MockTransport(answer), gap=0).length_of("The Band", "Opening") == 200
    down = clients.MusicBrainz(transport=httpx.MockTransport(lambda r: httpx.Response(503)), gap=0)
    assert down.length_of("The Band", "Opening") is None


def test_two_songs_of_one_album_are_one_download(world, make):
    world.wanted = [wanted(kind="recording", mbid=None, title=t, origin="discovery") for t in ("Opening", "Closing Time")]
    world.peers = [peer("anna", "The Band - Great Album")]
    d = make()
    d.sync()
    d.start_next(), d.start_next()
    only(world)
    d.flush_reports()
    assert {s for _, s in world.reports} == {"grabbed"} and len(world.reports) == 2


def test_album_is_found_by_name_not_its_single():
    groups = [{"id": "single", "title": "The Wall", "primary-type": "Single", "first-release-date": "1979"},
              {"id": "live", "title": "The Wall", "primary-type": "Album", "secondary-types": ["Live"], "first-release-date": "1978"},
              {"id": "other", "title": "The Wall Tour", "primary-type": "Album", "first-release-date": "1970"},
              {"id": "right", "title": "The Wall", "primary-type": "Album", "first-release-date": "1979-11-30"}]
    mb = clients.MusicBrainz(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"release-groups": groups})), gap=0)
    assert mb.find_album("Pink Floyd", "The Wall") == "right"


# --- limits ---


def test_daily_limit_is_never_passed(world, make):
    world.wanted, world.peers = [wanted()], [peer("anna", "The Band - Great Album")]
    d = make(daily_bytes=100_000)
    d.store.add_traffic(50_000)
    d.tick()
    job = d.store.jobs("queued")[0]
    assert not world.batches and job["attempts"] == 0 and job["note"] == "daily limit reached"
    d.store.db.execute("UPDATE traffic SET at = at - 86401")  # a day later
    d.store.db.execute("UPDATE job SET next_try = 0")
    d.tick()
    assert len(world.batches) == 1


def test_running_downloads_count_against_the_limit(world, make):
    d = make(daily_bytes=100_000)
    d.store.add(key="x", kind="release", artist="a", title="t", origin="user", priority=1, state="downloading", size=70_000, seen='{"t": 20000}')
    d.store.add_traffic(20_000)
    assert d.why_not(30_000) is None and d.why_not(30_001) == "daily limit reached"


def test_failed_and_restarted_transfers_count(world, make):
    world.wanted, world.peers = [wanted()], [peer("anna", "The Band - Great Album")]
    d = make()
    d.tick()
    t = world.batches[only(world)]["transfers"][0]
    for n in (5000, 8000, 3000):  # drops back: slskd started this file over
        t["bytesTransferred"] = n
        d.advance(d.store.jobs("downloading")[0])
    assert d.store.used_today() == 11_000


def test_total_limit_and_disk_space(world, make):
    assert make(total_bytes=10).why_not(11) == "total limit reached"
    assert make(min_free_bytes=10**18).why_not(1) == "not enough free disk space"


# --- when things go wrong ---


def test_next_peer_when_one_refuses_or_fails(world, make):
    world.wanted = [wanted()]
    world.peers = [peer(n, "The Band - Great Album", speed=s) for n, s in (("a", 10**7), ("b", 10**5), ("c", 10**3))]
    world.refuse = {"a"}
    d = make()
    d.tick()
    first = only(world)
    assert world.batches[first]["user"] == "b"
    world.batches[first]["transfers"][1]["state"] = "Completed, Errored"
    d.tick(), d.tick()
    assert len(world.batches) == 1  # slskd may still be retrying
    d.tick()
    assert [b["user"] for b in world.batches.values()] == ["b", "c"]


def test_queue_page_shows_progress_and_removes_a_running_download(world, make):
    world.wanted, world.peers = [wanted()], [peer("a", "Great Album")]
    d = make()
    d.tick()
    (job,) = world.queue["jobs"]
    assert (job["state"], job["title"], job["done"]) == ("downloading", "Great Album", 0) and job["size"] > 0
    assert world.queue["daily_limit"] == d.cfg.daily_bytes and job["wanted_ids"]
    batch = only(world)
    world.batches[batch]["transfers"][0]["bytesTransferred"] = 5000
    d.tick()
    assert world.queue["jobs"][0]["done"] == 5000 and world.queue["jobs"][0]["speed"] > 0
    (world.downloads / batch).mkdir(exist_ok=True)
    world.remove = {"Great Album"}
    d.tick()
    assert not d.store.jobs("queued", "downloading") and not (world.downloads / batch).exists()
    ids = {t["id"] for t in world.batches[batch]["transfers"]}
    assert {i for i, gone in world.cancelled if not gone} == ids == {i for i, gone in world.cancelled if gone}  # stopped, and off its list
    d.tick()
    assert world.queue["jobs"] == [] and d.store.used_today() == 5000  # what was fetched still counts


def test_queue_page_removes_what_is_waiting(world, make):
    world.wanted, world.peers = [wanted()], []
    d = make()
    d.tick()
    assert world.queue["jobs"][0]["state"] == "queued" and "nobody" in world.queue["jobs"][0]["note"]
    world.remove, world.wanted = {"Great Album"}, []
    d.tick()
    assert not d.store.jobs("queued")


def test_stalled_download_moves_on(world, make):
    world.wanted, world.peers = [wanted()], [peer("a", "Great Album"), peer("b", "Great Album", speed=1)]
    d = make()
    d.tick()
    d.store.db.execute("UPDATE job SET progress_at = progress_at - 1801")
    d.tick()
    assert [b["user"] for b in world.batches.values()] == ["a", "b"]


@pytest.mark.parametrize("content", [lambda s, n: b"x" * n, lambda s, n: flac(s + 60, n), lambda s, n: flac(s, n + 5000)],
                         ids=["not audio", "wrong length", "wrong size"])
def test_bad_files_are_not_uploaded(world, make, content):
    w = wanted()
    world.wanted, world.peers = [w], [peer("a", "Great Album")]
    d = make()
    d.tick()
    batch = only(world)
    world.deliver(batch, content)
    d.tick()
    assert not world.objects and not (world.downloads / batch).exists()
    assert world.reports[-1] == (w["id"], "wanted") and d.store.jobs("queued")[0]["attempts"] == 1


def test_gives_up_after_a_while_and_tells_muse(world, make):
    w = wanted()
    world.wanted = [w]
    d = make()
    for _ in range(len(W.RETRY_AFTER) + 1):
        d.tick()
        d.store.db.execute("UPDATE job SET next_try = 0")
    d.tick()
    assert d.store.jobs("failed") and world.reports[-1] == (w["id"], "failed")
    n = len(world.searches)
    d.tick()
    assert len(world.searches) == n
    world.wanted = [w]  # someone asks again
    d.tick()
    assert len(world.searches) > n


def test_s3_down_keeps_the_files_and_retries(world, make):
    world.wanted, world.peers, world.s3_up = [wanted()], [peer("a", "Great Album")], False
    d = make()
    d.tick()
    world.deliver(only(world))
    d.tick()
    assert len(d.store.jobs("uploading")) == 1
    world.s3_up = True
    d2 = make()  # and it survives a restart
    d2.store.db.execute("UPDATE job SET next_try = 0")
    d2.tick()
    assert d2.store.jobs("done") and any(k.endswith("manifest.json") for k in world.objects)


def test_muse_down_reports_later(world, make):
    w = wanted()
    world.wanted, world.peers = [w], [peer("a", "Great Album")]
    d = make()
    d.tick()
    world.muse_up = False
    d.tick()
    assert not world.reports
    world.muse_up = True
    d.tick()
    assert world.reports == [(w["id"], "grabbed")]


def test_not_logged_in_burns_no_attempts(world, make):
    world.wanted, world.logged_in = [wanted()], False
    d = make()
    d.tick()
    assert not world.searches and d.store.jobs("queued")[0]["attempts"] == 0


def test_dismissed_and_future_items_are_dropped(world, make):
    world.wanted = [wanted(release_date="2999-01-01", mbid="future"), wanted()]
    d = make()
    d.sync()
    assert [j["mbid"] for j in d.store.jobs("queued")] == [RG]
    world.wanted = []
    d.sync()
    assert not d.store.jobs("queued")


def test_mp3_only_after_waiting_for_lossless(world, make):
    world.wanted, world.peers = [wanted()], [peer("mp3", "Great Album", ext="mp3", kbps=320)]
    d = make()
    d.sync()
    for attempt in range(2):
        d.start_next()
        job = d.store.jobs("queued")[0]
        assert job["attempts"] == attempt + 1
        d.store.update(job, next_try=0)
    d.start_next()
    assert d.store.jobs("downloading")


def test_converted_mp3_gets_one_second_opinion(world, make, monkeypatch):
    monkeypatch.setattr(audio, "check", lambda p: "lossy")
    world.wanted, world.peers = [wanted()], [peer(n, "Great Album") for n in "abc"]
    d = make()
    d.sync()
    d.start_next()
    world.deliver(only(world))
    d.tick()
    assert len(world.batches) == 2 and d.store.jobs("downloading")
    world.deliver(list(world.batches)[1])
    d.tick()
    assert len(world.batches) == 2 and d.store.jobs("done")


def _wav(path, cutoff=None, slope=False):
    """10 s of noise; `cutoff` like an MP3 encoder, `slope` like a dull recording."""
    n = 44100 * 10
    spec = np.fft.rfft(np.random.default_rng(1).normal(0, 0.1, n))
    hz = np.fft.rfftfreq(n, 1 / 44100)
    if cutoff:
        spec[hz > cutoff] *= 1e-4
    if slope:
        spec *= 10 ** (-hz / 1000 * 4 / 20)  # 4 dB per kHz
    sf.write(path, np.fft.irfft(spec), 44100, subtype="PCM_16")
    return path


def test_flac_is_decoded_and_judged(tmp_path):
    assert real_check(_wav(tmp_path / "real.flac")) == "ok"
    assert real_check(_wav(tmp_path / "dull.flac", slope=True)) == "ok"
    for cutoff in (16000, 19000, 20000):
        assert real_check(_wav(tmp_path / f"{cutoff}.flac", cutoff)) == "lossy"
    whole = (tmp_path / "real.flac").read_bytes()
    (tmp_path / "cut.flac").write_bytes(whole[: len(whole) // 2])
    assert real_check(tmp_path / "cut.flac") == "damaged"
    head = bytearray(whole)
    head[26:42] = b"x" * 16  # another MD5 than the audio has
    (tmp_path / "md5.flac").write_bytes(head)
    assert real_check(tmp_path / "md5.flac") == "damaged"


# --- choosing ---

ALBUM = {"artist": "The Band", "title": "Great Album", "tracks": [
    {"title": t, "artist": "The Band", "disc": 1, "no": i, "seconds": s} for i, (t, s) in enumerate(SONGS, 1)]}


def test_flac_beats_faster_mp3_and_hires():
    hires = peer("hires", "Great Album")
    for f in hires["files"]:
        f["bitDepth"], f["sampleRate"] = 24, 96000
    r = [peer("mp3", "Great Album", ext="mp3", kbps=320, speed=10**8), hires, peer("cd", "Great Album"),
         peer("low", "Great Album", ext="mp3", kbps=128)]
    assert [c["username"] for c in match.rank_albums(r, ALBUM)] == ["cd", "hires", "mp3"]
    assert [c["username"] for c in match.rank_albums(r, ALBUM, allow_lossy=False)] == ["cd", "hires"]


def test_copies_are_compared_with_each_other():
    r = [peer(f"p{i}", "Great Album", size=20_000_000 + i * 1000, speed=10**6) for i in range(5)]
    r += [peer("fake", "Great Album", size=11_000_000, speed=10**7), peer("odd", "Great Album", size=21_000_000, speed=10**6)]
    order = [c["username"] for c in match.rank_albums(r, ALBUM)]
    assert order[0] == "p0" and order[-2:] == ["odd", "fake"]


def test_apple_lossless_is_lossless_but_aac_is_not():
    r = [peer("alac", "Great Album", ext="m4a", kbps=900), peer("aac", "Great Album", ext="m4a", kbps=256)]
    assert [c["username"] for c in match.rank_albums(r, ALBUM, allow_lossy=False)] == ["alac"]


def test_incomplete_or_wrong_length_albums_are_refused():
    assert not match.rank_albums([peer("a", "Great Album", songs=SONGS[:2])], ALBUM)
    assert not match.rank_albums([peer("a", "Great Album", songs=[(t, s + 30) for t, s in SONGS])], ALBUM)
    assert not match.rank_albums([peer("a", "Great Album")], ALBUM, max_bytes=100)


def test_disc_folders_count_as_one_album():
    a = {**ALBUM, "tracks": [{**t, "disc": d} for t, d in zip(ALBUM["tracks"], (1, 1, 2))]}
    p = peer("a", "Great Album\\CD1", songs=SONGS[:2])
    p["files"] += peer("a", "Great Album\\CD2", songs=SONGS[2:])["files"]
    assert len(match.rank_albums([p], a)[0]["files"]) == 3


@pytest.mark.parametrize("name,title,ok", [
    ("03 - Karma Police.flac", "Karma Police", True),
    ("Radiohead - OK Computer - 06 - Karma Police.flac", "Karma Police", True),
    ("06_karma_police.flac", "Karma Police", True),
    ("1-06 Karma Police (Live).flac", "Karma Police", False),
    ("Karma Police (Remix).flac", "Karma Police", False),
    ("Airbag.flac", "Karma Police", False),
    ("01 Halo (feat. Someone).mp3", "Halo", True),
    ("04 I.flac", "I", True),
    ("04 Is It.flac", "I", False),
    ("05 - 夜に駆ける.flac", "夜に駆ける", True),
    ("Live Forever.flac", "Live Forever", True),
    ("02 - Björk - Jóga.flac", "Joga", True),
])
def test_titles(name, title, ok):
    assert bool(match.title_fits(name, title, "Radiohead")) is ok


def test_query_has_no_punctuation():
    assert match.query("AC/DC", "Who Made Who?") == "AC DC Who Made Who"
    assert match.query("Guns N' Roses", "-Don't Cry (feat. X)") == "Guns N Roses Dont Cry"


# --- the importer trusts nothing ---


def _manifest(**kw) -> dict:
    return {"wanted_ids": [], "artist": "A", "album": "B", "year": 2000, "cover": False,
            "files": [{"name": "01-01.flac", "size": 9000, "sha256": "x", "title": "T", "artist": "A", "disc": 1, "no": 1}], **kw}


@pytest.mark.parametrize("name", ["../../etc/passwd", "/abs.flac", "01-01.sh", "a/01-01.flac", "01-01.flac\n", ""])
def test_manifest_file_names(name):
    m = _manifest()
    m["files"][0]["name"] = name
    with pytest.raises(I.BadManifest):
        I.check_manifest(json.dumps(m).encode())


def test_damaged_upload_is_set_aside_not_deleted(world, importer):
    item = str(uuid.uuid4())
    world.objects = {f"inbox/{item}/manifest.json": json.dumps(_manifest()).encode(), f"inbox/{item}/01-01.flac": flac(100, 9000),
                     f"inbox/{uuid.uuid4()}/01-01.flac": b"still uploading", "audio/untouched.flac": b"library"}
    before = dict(world.objects)
    importer.once()
    assert not world.library and f"inbox/{item}/rejected.json" in world.objects
    assert all(k in world.objects for k in before if not k.endswith("manifest.json"))
    importer.once()  # not tried again


def test_songs_mono_has_are_skipped(world, make, importer):
    world.wanted, world.peers = [wanted()], [peer("a", "Great Album")]
    world.library = [{"title": "opening", "artist": "The Band", "duration": 201.0}]
    d = make()
    d.tick()
    world.deliver(only(world))
    d.tick()
    importer.once()
    assert [s["title"] for s in world.library] == ["opening", "The Second One", "Closing Time"]


def test_mono_down_keeps_the_inbox(world, make, importer):
    world.wanted, world.peers = [wanted()], [peer("a", "Great Album")]
    d = make()
    d.tick()
    world.deliver(only(world))
    d.tick()
    n = len(world.objects)
    importer.mono = Mono("http://mono", "admin", httpx.MockTransport(lambda r: httpx.Response(502)))
    importer.once()
    assert len(world.objects) == n
