"""The file store (S3 API; MinIO locally). Uploads are streamed in, the SHA-256 computed on the way."""

from __future__ import annotations

import hashlib
from functools import lru_cache
from typing import BinaryIO

from django.conf import settings


class TooLarge(Exception):
    pass


@lru_cache(maxsize=1)
def _client():
    import boto3
    from botocore.config import Config

    cfg = settings.FILE_STORE
    return boto3.client(
        "s3", endpoint_url=cfg["endpoint"], aws_access_key_id=cfg["access_key"], aws_secret_access_key=cfg["secret_key"],
        region_name=cfg["region"],
        config=Config(connect_timeout=cfg["connect_timeout"], read_timeout=cfg["read_timeout"],
                      retries={"max_attempts": cfg["retries"], "mode": "standard"}, signature_version="s3v4",
                      s3={"addressing_style": "path"}),
    )


class HashingReader:
    """Wraps the uploaded file: counts and hashes every byte boto3 reads, and refuses past max_bytes."""

    def __init__(self, src: BinaryIO, max_bytes: int):
        self.src, self.max_bytes = src, max_bytes
        self.sha = hashlib.sha256()
        self.size = 0

    def read(self, n: int = -1) -> bytes:
        data = self.src.read(n)
        self.size += len(data)
        if self.size > self.max_bytes:
            raise TooLarge()
        self.sha.update(data)
        return data


def put_stream(key: str, src: BinaryIO, max_bytes: int, content_type: str) -> tuple[str, int]:
    """Streams src to the store (multipart above the part size). Returns (sha256 hex, size)."""
    from boto3.s3.transfer import TransferConfig

    part = settings.FILE_STORE["part_size_mb"] * 1024 * 1024
    reader = HashingReader(src, max_bytes)
    _client().upload_fileobj(reader, settings.FILE_STORE["bucket"], key,
                             ExtraArgs={"ContentType": content_type or "application/octet-stream"},
                             Config=TransferConfig(multipart_threshold=part, multipart_chunksize=part, use_threads=False))
    return reader.sha.hexdigest(), reader.size


def delete(key: str) -> None:
    _client().delete_object(Bucket=settings.FILE_STORE["bucket"], Key=key)
