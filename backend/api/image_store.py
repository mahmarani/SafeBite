"""Deployment-ready image storage abstraction and signed media URL helpers.

Uses MongoDB GridFS by default (persistent across stateless container/PaaS deploys
via the existing MONGODB_URI with zero extra cloud infrastructure), and supports
optional local disk or S3-compatible object storage via IMAGE_STORAGE_BACKEND.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import re
import time
from typing import Literal, Protocol

import gridfs

from backend.api.db import get_database

MediaVariant = Literal["full", "thumb"]
MEDIA_URL_TTL_SECONDS = 900
GRIDFS_COLLECTION = "scan_images"


class ImageStore(Protocol):
    provider_name: str

    def put(self, key: str, data: bytes, content_type: str, metadata: dict[str, str]) -> None: ...
    def get(self, key: str) -> tuple[bytes, str] | None: ...
    def delete(self, key: str) -> None: ...
    def delete_prefix(self, prefix: str) -> int: ...


class GridFSImageStore:
    """MongoDB GridFS storage backend suitable for local and cloud deployments."""

    provider_name = "gridfs"

    def _fs(self) -> tuple[gridfs.GridFS, object]:
        db = get_database()
        return gridfs.GridFS(db, collection=GRIDFS_COLLECTION), db[f"{GRIDFS_COLLECTION}.files"]

    def put(self, key: str, data: bytes, content_type: str, metadata: dict[str, str]) -> None:
        fs, files = self._fs()
        # Replace any existing object at the same key before inserting.
        for existing in files.find({"filename": key}, {"_id": 1}):
            fs.delete(existing["_id"])
        fs.put(data, filename=key, content_type=content_type, metadata=metadata)

    def get(self, key: str) -> tuple[bytes, str] | None:
        fs, _ = self._fs()
        grid_out = fs.find_one({"filename": key})
        if grid_out is None:
            return None
        return grid_out.read(), (grid_out.content_type or "image/webp")

    def delete(self, key: str) -> None:
        fs, files = self._fs()
        for existing in files.find({"filename": key}, {"_id": 1}):
            fs.delete(existing["_id"])

    def delete_prefix(self, prefix: str) -> int:
        fs, files = self._fs()
        pattern = f"^{re.escape(prefix)}"
        deleted = 0
        for existing in files.find({"filename": {"$regex": pattern}}, {"_id": 1}):
            fs.delete(existing["_id"])
            deleted += 1
        return deleted


class LocalDiskImageStore:
    """Optional filesystem store for single-volume self-hosted setups."""

    provider_name = "local"

    def __init__(self, root_dir: str | None = None) -> None:
        self.root = Path(root_dir or os.getenv("IMAGE_STORAGE_DIR", "backend/data/scan_images")).resolve()

    def _resolve(self, key: str) -> Path:
        clean = key.lstrip("/").replace("..", "")
        target = (self.root / clean).resolve()
        if not str(target).startswith(str(self.root)):
            raise ValueError("Invalid storage key path.")
        return target

    def put(self, key: str, data: bytes, content_type: str, metadata: dict[str, str]) -> None:
        path = self._resolve(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def get(self, key: str) -> tuple[bytes, str] | None:
        path = self._resolve(key)
        if not path.is_file():
            return None
        return path.read_bytes(), "image/webp"

    def delete(self, key: str) -> None:
        path = self._resolve(key)
        if path.is_file():
            path.unlink()

    def delete_prefix(self, prefix: str) -> int:
        target = self._resolve(prefix.rstrip("/"))
        if not target.exists():
            return 0
        count = 0
        for file_path in sorted(target.rglob("*"), reverse=True):
            if file_path.is_file():
                file_path.unlink()
                count += 1
            elif file_path.is_dir():
                try:
                    file_path.rmdir()
                except OSError:
                    pass
        return count


class S3ImageStore:
    """Optional S3 / Cloudflare R2 / MinIO object store (requires boto3 & S3_BUCKET)."""

    provider_name = "s3"

    def __init__(self) -> None:
        import boto3  # type: ignore[import-not-found]

        self.bucket = os.environ["S3_BUCKET"]
        self.client = boto3.client(
            "s3",
            endpoint_url=os.getenv("S3_ENDPOINT_URL") or None,
            region_name=os.getenv("S3_REGION") or None,
        )

    def put(self, key: str, data: bytes, content_type: str, metadata: dict[str, str]) -> None:
        self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            Metadata=metadata,
        )

    def get(self, key: str) -> tuple[bytes, str] | None:
        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=key)
        except Exception:
            return None
        return obj["Body"].read(), obj.get("ContentType", "image/webp")

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def delete_prefix(self, prefix: str) -> int:
        deleted = 0
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            objs = [{"Key": item["Key"]} for item in page.get("Contents", [])]
            if objs:
                self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": objs})
                deleted += len(objs)
        return deleted


def get_image_store() -> ImageStore:
    backend = os.getenv("IMAGE_STORAGE_BACKEND", "gridfs").strip().lower()
    if backend == "local":
        return LocalDiskImageStore()
    if backend == "s3":
        return S3ImageStore()
    return GridFSImageStore()


def build_scan_image_key(user_id: str, scan_id: str, variant: MediaVariant) -> str:
    return f"users/{user_id}/scans/{scan_id}/{variant}.webp"


def _media_signing_key() -> bytes:
    secret = os.getenv("MEDIA_SIGNING_SECRET") or os.getenv(
        "JWT_SECRET", "local-development-secret-change-before-deployment"
    )
    return hashlib.sha256(f"safebite-media-v1:{secret}".encode("utf-8")).digest()


def _sign_media_payload(user_id: str, scan_id: str, variant: str, exp: int) -> str:
    message = f"{user_id}:{scan_id}:{variant}:{exp}".encode("utf-8")
    return hmac.new(_media_signing_key(), message, hashlib.sha256).hexdigest()


def create_signed_media_url(
    user_id: str,
    scan_id: str,
    variant: MediaVariant,
    ttl_seconds: int = MEDIA_URL_TTL_SECONDS,
) -> str:
    exp = int(time.time()) + ttl_seconds
    sig = _sign_media_payload(user_id, scan_id, variant, exp)
    return f"/media/scans/{scan_id}/{variant}?uid={user_id}&exp={exp}&sig={sig}"


def verify_signed_media_url(user_id: str, scan_id: str, variant: str, exp: int, sig: str) -> bool:
    if variant not in ("full", "thumb"):
        return False
    if exp < int(time.time()):
        return False
    expected = _sign_media_payload(user_id, scan_id, variant, exp)
    return hmac.compare_digest(expected, sig)
