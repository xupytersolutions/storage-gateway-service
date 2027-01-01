# pyright: reportUnknownMemberType=false
from __future__ import annotations

import gzip
import hashlib
import os
import tempfile
from dataclasses import dataclass
from typing import BinaryIO

import zstandard as zstd

from app.core.constants import COMPRESSION_GZIP, COMPRESSION_NONE, COMPRESSION_ZSTD
from app.core.errors import AppError


@dataclass
class StoredBlob:
    path: str
    stored_size: int
    stored_sha256: str
    original_size: int
    original_sha256: str
    compression: str


def _compress_source(src: BinaryIO, raw: BinaryIO, compression: str) -> None:
    if compression == COMPRESSION_GZIP:
        gzip_writer = gzip.GzipFile(fileobj=raw, mode="wb")
        try:
            while True:
                chunk = src.read(64 * 1024)
                if not chunk:
                    break
                gzip_writer.write(chunk)
        finally:
            gzip_writer.close()
        return
    if compression == COMPRESSION_ZSTD:
        ctx = zstd.ZstdCompressor(level=3)
        writer = ctx.stream_writer(raw, closefd=False)
        try:
            while True:
                chunk = src.read(64 * 1024)
                if not chunk:
                    break
                writer.write(chunk)
        finally:
            writer.close()
        return
    raise AppError("VALIDATION_ERROR", message=f"Unsupported compression: {compression}")


def _stored_hash_size(path: str) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def prepare_stored_blob(
    source_path: str,
    *,
    compression: str,
    original_sha256: str,
    original_size: int,
) -> StoredBlob:
    if compression == COMPRESSION_NONE:
        size, stored_sha = _stored_hash_size(source_path)
        return StoredBlob(
            path=source_path,
            stored_size=size,
            stored_sha256=stored_sha,
            original_size=original_size,
            original_sha256=original_sha256,
            compression=COMPRESSION_NONE,
        )
    fd, out_path = tempfile.mkstemp(prefix="sg-comp-")
    try:
        with os.fdopen(fd, "wb") as raw:
            with open(source_path, "rb") as src:
                _compress_source(src, raw, compression)
        stored_size, stored_sha = _stored_hash_size(out_path)
        return StoredBlob(
            path=out_path,
            stored_size=stored_size,
            stored_sha256=stored_sha,
            original_size=original_size,
            original_sha256=original_sha256,
            compression=compression,
        )
    except Exception:
        try:
            os.remove(out_path)
        except OSError:
            pass
        raise
