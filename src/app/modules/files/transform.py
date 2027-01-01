# pyright: reportUnknownMemberType=false
from __future__ import annotations

import gzip
import hashlib
import os
import tempfile
import zipfile
import zlib
from collections.abc import AsyncIterator, Iterator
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


def sha256_fileobj(source: BinaryIO) -> str:
    h = hashlib.sha256()
    source.seek(0)
    for chunk in iter(lambda: source.read(64 * 1024), b""):
        h.update(chunk)
    source.seek(0)
    return h.hexdigest()


def spool_to_temp(source: BinaryIO, *, max_bytes: int) -> tuple[str, int, str]:
    h = hashlib.sha256()
    size = 0
    fd, path = tempfile.mkstemp(prefix="sg-up-")
    try:
        with os.fdopen(fd, "wb") as tmp:
            source.seek(0)
            while True:
                chunk = source.read(64 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise AppError("FILE_TOO_LARGE", message="File exceeds max allowed size")
                h.update(chunk)
                tmp.write(chunk)
    except Exception:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    return path, size, h.hexdigest()


def prepare_stored_blob(
    source_path: str,
    *,
    compression: str,
    original_sha256: str,
    original_size: int,
) -> StoredBlob:
    if compression == COMPRESSION_NONE:
        # hash stored = original
        h = hashlib.sha256()
        size = 0
        with open(source_path, "rb") as f:
            for chunk in iter(lambda: f.read(64 * 1024), b""):
                h.update(chunk)
                size += len(chunk)
        return StoredBlob(
            path=source_path,
            stored_size=size,
            stored_sha256=h.hexdigest(),
            original_size=original_size,
            original_sha256=original_sha256,
            compression=COMPRESSION_NONE,
        )

    fd, out_path = tempfile.mkstemp(prefix="sg-comp-")
    try:
        with os.fdopen(fd, "wb") as raw:
            with open(source_path, "rb") as src:
                if compression == COMPRESSION_GZIP:
                    # gzip stream
                    gw = gzip.GzipFile(fileobj=raw, mode="wb")
                    try:
                        while True:
                            chunk = src.read(64 * 1024)
                            if not chunk:
                                break
                            gw.write(chunk)
                    finally:
                        gw.close()  # pyright: ignore[reportUnknownMemberType]
                    # we need stored hash/size; easier recompute by reading out_path
                elif compression == COMPRESSION_ZSTD:
                    cctx = zstd.ZstdCompressor(level=3)
                    writer = cctx.stream_writer(raw, closefd=False)
                    try:
                        while True:
                            chunk = src.read(64 * 1024)
                            if not chunk:
                                break
                            writer.write(chunk)
                    finally:
                        writer.close()
                else:
                    raise AppError(
                        "VALIDATION_ERROR", message=f"Unsupported compression: {compression}"
                    )
        # recompute stored hash/size from output (simpler than wrapping)
        sh = hashlib.sha256()
        ss = 0
        with open(out_path, "rb") as f:
            for chunk in iter(lambda: f.read(64 * 1024), b""):
                sh.update(chunk)
                ss += len(chunk)
        return StoredBlob(
            path=out_path,
            stored_size=ss,
            stored_sha256=sh.hexdigest(),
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


async def iter_decompressed(
    chunks: AsyncIterator[bytes],
    *,
    compression: str,
) -> AsyncIterator[bytes]:
    if compression == COMPRESSION_NONE:
        async for chunk in chunks:
            yield chunk
        return
    if compression == COMPRESSION_GZIP:
        dobj = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
        async for chunk in chunks:
            out = dobj.decompress(chunk)
            if out:
                yield out
        tail = dobj.flush()
        if tail:
            yield tail
        return
    if compression == COMPRESSION_ZSTD:
        dctx = zstd.ZstdDecompressor()
        dobj = dctx.decompressobj()
        async for chunk in chunks:
            out = dobj.decompress(chunk)
            if out:
                yield out
        # zstd frames flush via decompress; no separate flush needed
        return
    raise AppError("VALIDATION_ERROR", message=f"Unsupported compression: {compression}")


def iter_file_range(
    path: str, *, start: int = 0, end: int | None = None, chunk_size: int = 64 * 1024
) -> Iterator[bytes]:
    with open(path, "rb") as f:
        if start:
            f.seek(start)
        remaining = None if end is None else end - start + 1
        while remaining is None or remaining > 0:
            n = chunk_size if remaining is None else min(chunk_size, remaining)
            chunk = f.read(n)
            if not chunk:
                break
            if remaining is not None:
                remaining -= len(chunk)
            yield chunk


def safe_extract_zip(
    zip_path: str,
    *,
    max_entries: int = 500,
    max_total_bytes: int = 1024 * 1024 * 1024,
    max_entry_bytes: int = 100 * 1024 * 1024,
) -> list[tuple[str, str, int]]:
    """Extract to temp files. Returns [(arcname, temp_path, size)]."""
    out: list[tuple[str, str, int]] = []
    total = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > max_entries:
            raise AppError("VALIDATION_ERROR", message="Zip contains too many files")
        for info in infos:
            name = info.filename
            normalized = name.replace("\\", "/")
            parts = [p for p in normalized.split("/") if p]
            if not parts or name.startswith("/") or name.startswith("\\") or ".." in parts:
                raise AppError("VALIDATION_ERROR", message="Zip contains unsafe paths")
            if info.file_size > max_entry_bytes:
                raise AppError("FILE_TOO_LARGE", message="Zip entry exceeds max allowed size")
            total += info.file_size
            if total > max_total_bytes:
                raise AppError("FILE_TOO_LARGE", message="Zip contents exceed max allowed size")
            fd, tmp = tempfile.mkstemp(prefix="sg-zip-")
            size = 0
            try:
                with os.fdopen(fd, "wb") as dst:
                    with zf.open(info, "r") as src:
                        while True:
                            chunk = src.read(64 * 1024)
                            if not chunk:
                                break
                            size += len(chunk)
                            if (
                                size > max_entry_bytes
                                or total - info.file_size + size > max_total_bytes
                            ):
                                raise AppError(
                                    "FILE_TOO_LARGE", message="Zip entry exceeds max allowed size"
                                )
                            dst.write(chunk)
                out.append(("/".join(parts), tmp, size))
            except Exception:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
    return out


def build_zip(paths: list[tuple[str, str]], out_path: str) -> None:
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for arcname, src in paths:
            zf.write(src, arcname=arcname)


def make_temp_path(prefix: str = "sg-") -> str:
    fd, path = tempfile.mkstemp(prefix=prefix)
    os.close(fd)
    return path
