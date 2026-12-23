"""python -m digger run | import | status | doctor"""

from __future__ import annotations

import logging
import sys
import time

from .clients import Muse, MusicBrainz, Slskd, Unavailable
from .config import ImportSettings, MuseSettings, RunSettings, S3Settings
from .inbox import Inbox


def need(**values: str) -> None:
    missing = [k for k, v in values.items() if not v]
    if missing:
        sys.exit(f"not configured: {', '.join(missing)}")


def status() -> None:
    from .store import Store

    cfg = RunSettings()
    s = Store(cfg.state / "digger.db")
    print(f"last 24 h: {s.used_today() / 1e9:.2f} of {cfg.daily_bytes / 1e9:.0f} GB, {s.reserved() / 1e9:.2f} GB on its way")
    for state in ("downloading", "uploading", "queued", "done", "failed"):
        jobs = s.jobs(state)
        print(f"\n{state}: {len(jobs)}")
        for j in jobs[-15:]:
            wait = f", next try in {(j['next_try'] - time.time()) / 3600:.1f} h" if state == "queued" and j["next_try"] > time.time() else ""
            print(f"  {j['id']:>4}  {j['artist']} - {j['title'] or '(artist)'}{f'  [{j['note']}{wait}]' if j['note'] else ''}")


def doctor() -> None:
    cfg, bad = RunSettings(), 0

    def slskd() -> str:
        st = Slskd(cfg.slskd_url, cfg.slskd_key).state()
        if not st["server"]["isLoggedIn"]:
            raise Unavailable("reachable, but not logged in to Soulseek (docker compose logs slskd)")
        return f"logged in, slskd {st['version']['current']}"

    def musicbrainz() -> str:
        if MusicBrainz(cfg.proxy).find_album("Radiohead", "In Rainbows") is None:
            raise Unavailable("no answer that makes sense")
        return "ok" + (" (through the VPN)" if cfg.proxy else " (NOT through a VPN: DIGGER_PROXY is empty)")

    def s3() -> str:
        Inbox(S3Settings()).check()
        return "can write to the inbox"

    checks = {"Soulseek": slskd, "MusicBrainz": musicbrainz, "Muse": lambda: f"{len(Muse(MuseSettings()).wanted())} items on the wanted list", "S3": s3}
    for name, check in checks.items():
        try:
            print(f"ok    {name}: {check()}")
        except Exception as e:
            bad += 1
            print(f"FAIL  {name}: {e}")
    sys.exit(1 if bad else 0)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpcore", "botocore", "boto3", "s3transfer"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "status":
        return status()
    if cmd == "doctor":
        return doctor()
    s3, muse = S3Settings(), MuseSettings()
    common = dict(DIGGER_S3_BUCKET=s3.bucket, DIGGER_S3_ACCESS_KEY=s3.access_key, DIGGER_S3_SECRET_KEY=s3.secret_key,
                  DIGGER_MUSE_URL=muse.url, DIGGER_MUSE_KEY=muse.key)
    if cmd == "run":
        from .store import Store
        from .worker import Worker

        cfg = RunSettings()
        need(**common, DIGGER_SLSKD_KEY=cfg.slskd_key)
        Worker(cfg, Store(cfg.state / "digger.db"), Slskd(cfg.slskd_url, cfg.slskd_key), Muse(muse), MusicBrainz(cfg.proxy), Inbox(s3)).run()
    elif cmd == "import":
        from .importer import Importer, Mono

        icfg = ImportSettings()
        need(**common, MUSE_MONO_URL=icfg.mono_url, DIGGER_MONO_ADMIN_TOKEN=icfg.mono_token)
        Importer(icfg, Inbox(s3), Mono(icfg.mono_url, icfg.mono_token), Muse(muse)).run()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
