"""The S3 inbox: how music travels from the download server to Muse's side.

    <prefix><id>/01-01.flac ... cover.jpg
    <prefix><id>/manifest.json      written last: an album without it is still being uploaded

The two servers never connect to each other for this. The download server only needs a key that
may write below <prefix>; the importer reads, checks everything again and empties it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

from .clients import Unavailable
from .config import S3Settings

log = logging.getLogger("digger.inbox")

MANIFEST = "manifest.json"
MAX_MANIFEST = 1_000_000
ID = re.compile(r"[a-f0-9-]{36}")
FILE = re.compile(r"\d{2,3}-\d{2,3}\.(?:flac|mp3|m4a)")


class BadManifest(ValueError):
    pass


def client(s: S3Settings) -> Any:
    import boto3
    from botocore.config import Config

    # path-style and "when_required" checksums: what MinIO and other S3 servers understand
    return boto3.client(
        "s3", endpoint_url=s.endpoint or None, aws_access_key_id=s.access_key, aws_secret_access_key=s.secret_key,
        region_name=s.region,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, connect_timeout=10, read_timeout=120,
                      retries={"max_attempts": 5, "mode": "standard"},
                      request_checksum_calculation="when_required", response_checksum_validation="when_required"))


def sha256(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Inbox:
    def __init__(self, s: S3Settings, s3: Any = None) -> None:
        self.s, self.s3 = s, s3 or client(s)

    def _key(self, *parts: str) -> str:
        return self.s.prefix + "/".join(parts)

    def _do(self, what: str, fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except Exception as e:  # botocore's ClientError / BotoCoreError, S3UploadFailedError, OSError
            raise Unavailable(f"S3 {what}: {e}") from e

    def put(self, item_id: str, files: dict[str, Path], manifest: dict, cover: bytes | None) -> None:
        for name, path in files.items():
            self._do("upload", self.s3.upload_file, str(path), self.s.bucket, self._key(item_id, name))
        if cover:
            self._do("upload", self.s3.put_object, Bucket=self.s.bucket, Key=self._key(item_id, "cover.jpg"), Body=cover)
        self._do("upload", self.s3.put_object, Bucket=self.s.bucket, Key=self._key(item_id, MANIFEST),
                 Body=json.dumps(manifest, ensure_ascii=False).encode(), ContentType="application/json")

    def check(self) -> None:
        """Can this key write here? Leaves nothing the importer would look at."""
        self._do("test write", self.s3.put_object, Bucket=self.s.bucket, Key=self._key("write-test"), Body=b"ok")

    def _list(self, prefix: str) -> list[str]:
        keys, token = [], None
        while True:
            kw = {"ContinuationToken": token} if token else {}
            r = self._do("list", self.s3.list_objects_v2, Bucket=self.s.bucket, Prefix=prefix, **kw)
            keys += [o["Key"] for o in r.get("Contents", [])]
            if not r.get("IsTruncated"):
                return keys
            token = r["NextContinuationToken"]

    def waiting(self) -> list[str]:
        """Ids of the albums that are completely uploaded."""
        out = []
        for key in self._list(self.s.prefix):
            item, _, name = key[len(self.s.prefix):].partition("/")
            if name == MANIFEST and ID.fullmatch(item):
                out.append(item)
        return out

    def manifest(self, item_id: str) -> dict:
        r = self._do("read", self.s3.get_object, Bucket=self.s.bucket, Key=self._key(item_id, MANIFEST))
        raw = self._do("read", r["Body"].read, MAX_MANIFEST + 1)
        return check_manifest(raw)

    def fetch(self, item_id: str, name: str, dest: Path) -> None:
        self._do("download", self.s3.download_file, self.s.bucket, self._key(item_id, name), str(dest))

    def remove(self, item_id: str) -> None:
        # the manifest goes first: a half-removed album must not look like a complete one
        keys = self._list(self._key(item_id, ""))
        for key in sorted(keys, key=lambda k: not k.endswith(f"/{MANIFEST}")):
            self._do("delete", self.s3.delete_object, Bucket=self.s.bucket, Key=key)

    def reject(self, item_id: str) -> None:
        """Set aside something that can't be imported, so it isn't tried forever. Nothing is deleted."""
        key = self._key(item_id, MANIFEST)
        self._do("copy", self.s3.copy_object, Bucket=self.s.bucket, Key=self._key(item_id, "rejected.json"),
                 CopySource={"Bucket": self.s.bucket, "Key": key})
        self._do("delete", self.s3.delete_object, Bucket=self.s.bucket, Key=key)


def check_manifest(raw: bytes) -> dict:
    """The download server is the least trusted machine here: believe nothing it wrote unchecked."""
    if len(raw) > MAX_MANIFEST:
        raise BadManifest("manifest too large")
    try:
        m = json.loads(raw)
        text = lambda v, n=500: None if v is None else str(v)[:n]  # noqa: E731
        num = lambda v: None if v is None else int(v)  # noqa: E731
        files = [{"name": f["name"], "size": int(f["size"]), "sha256": str(f["sha256"]), "title": text(f["title"]),
                  "artist": text(f["artist"]), "disc": num(f.get("disc")), "no": num(f.get("no"))} for f in m["files"]]
        out = {"wanted_ids": [str(w)[:64] for w in m.get("wanted_ids", [])][:200], "artist": text(m["artist"]), "album": text(m.get("album")),
               "year": num(m.get("year")), "cover": bool(m.get("cover")), "files": files}
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise BadManifest(f"unreadable manifest: {type(e).__name__}") from e
    if not files or len(files) > 500 or len({f["name"] for f in files}) != len(files):
        raise BadManifest("bad file list")
    if any(not isinstance(f["name"], str) or not FILE.fullmatch(f["name"]) or not 0 < f["size"] <= 4_000_000_000 for f in files):
        raise BadManifest("bad file name or size")
    return out
