# pyright: reportUnknownMemberType=false
from __future__ import annotations

import hashlib
import os
import tempfile
import zipfile
import zlib
from collections.abc import AsyncIterator, Iterator
from typing import BinaryIO

import zstandard as zstd

from app.core.constants import COMPRESSION_GZIP, COMPRESSION_NONE, COMPRESSION_ZSTD
from app.core.errors import AppError
from app.modules.files.transform_compress import StoredBlob as StoredBlob
from app.modules.files.transform_compress import prepare_stored_blob as prepare_stored_blob


def sha256_fileobj(source: BinaryIO) -> str:
    digest = hashlib.sha256()
    source.seek(0)
    for chunk in iter(lambda: source.read(64 * 1024), b""):
        digest.update(chunk)
    source.seek(0)
    return digest.hexdigest()


def spool_to_temp(source: BinaryIO, *, max_bytes: int) -> tuple[str, int, str]:
    digest = hashlib.sha256()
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
                digest.update(chunk)
                tmp.write(chunk)
    except Exception:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    return path, size, digest.hexdigest()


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
        decompressor = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
        async for chunk in chunks:
            out = decompressor.decompress(chunk)
            if out:
                yield out
        tail = decompressor.flush()
        if tail:
            yield tail
        return
    if compression == COMPRESSION_ZSTD:
        decompressor = zstd.ZstdDecompressor().decompressobj()
        async for chunk in chunks:
            out = decompressor.decompress(chunk)
            if out:
                yield out
        return
    raise AppError("VALIDATION_ERROR", message=f"Unsupported compression: {compression}")


def iter_file_range(
    path: str, *, start: int = 0, end: int | None = None, chunk_size: int = 64 * 1024
) -> Iterator[bytes]:
    with open(path, "rb") as handle:
        if start:
            handle.seek(start)
        remaining = None if end is None else end - start + 1
        while remaining is None or remaining > 0:
            count = chunk_size if remaining is None else min(chunk_size, remaining)
            chunk = handle.read(count)
            if not chunk:
                break
            if remaining is not None:
                remaining -= len(chunk)
            yield chunk


def _safe_arc_parts(name: str) -> list[str]:
    normalized = name.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    if not parts or name.startswith("/") or name.startswith("\\") or ".." in parts:
        raise AppError("VALIDATION_ERROR", message="Zip contains unsafe paths")
    return parts


def _write_entry(
    zf: zipfile.ZipFile, info: zipfile.ZipInfo, tmp: str, max_entry: int, remaining_total: int
) -> int:
    size = 0
    with open(tmp, "wb") as dst:
        with zf.open(info, "r") as src:
            while True:
                chunk = src.read(64 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_entry or size > remaining_total:
                    raise AppError("FILE_TOO_LARGE", message="Zip entry exceeds max allowed size")
                dst.write(chunk)
    return size


def safe_extract_zip(
    zip_path: str,
    *,
    max_entries: int = 500,
    max_total_bytes: int = 1024 * 1024 * 1024,
    max_entry_bytes: int = 100 * 1024 * 1024,
) -> list[tuple[str, str, int]]:
    out: list[tuple[str, str, int]] = []
    total = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if len(infos) > max_entries:
            raise AppError("VALIDATION_ERROR", message="Zip contains too many files")
        for info in infos:
            parts = _safe_arc_parts(info.filename)
            if info.file_size > max_entry_bytes:
                raise AppError("FILE_TOO_LARGE", message="Zip entry exceeds max allowed size")
            total += info.file_size
            if total > max_total_bytes:
                raise AppError("FILE_TOO_LARGE", message="Zip contents exceed max allowed size")
            fd, tmp = tempfile.mkstemp(prefix="sg-zip-")
            os.close(fd)
            try:
                size = _write_entry(
                    zf, info, tmp, max_entry_bytes, max_total_bytes - total + info.file_size
                )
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
