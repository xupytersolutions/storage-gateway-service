from __future__ import annotations

from collections.abc import Iterator
from typing import Literal

from app.config import settings
from app.core.constants import (
    RETENTION_EXPIRES_AT,
    RETENTION_KEEP,
    VISIBILITY_PUBLIC,
)
from app.db.models import FileObject
from app.modules.files.schemas import FileOut, Retention


def retention_out(row: FileObject) -> Retention:
    mode = (
        row.retention_mode
        if row.retention_mode in {RETENTION_KEEP, RETENTION_EXPIRES_AT, "idle"}
        else RETENTION_KEEP
    )
    return Retention(mode=mode, expires_at=row.expires_at, idle_days=row.idle_days)  # type: ignore[arg-type]


def file_out(row: FileObject, *, url: str | None, deduped: bool = False) -> FileOut:
    return FileOut(
        id=row.id,
        application_id=row.application_id,
        filename=row.filename,
        content_type=row.content_type,
        size_bytes=row.size_bytes,
        sha256=row.sha256,
        provider=row.provider_name,
        visibility=row.visibility,  # type: ignore[arg-type]
        status=row.status,
        deduped=deduped,
        retention=retention_out(row),
        last_accessed_at=row.last_accessed_at,
        created_at=row.created_at,
        url=url,
        download_url=f"{settings.api_prefix}/files/{row.id}/download",
        compression=(getattr(row, "compression", "none") or "none"),  # type: ignore[arg-type]
        original_size_bytes=getattr(row, "original_size_bytes", None),
        original_sha256=getattr(row, "original_sha256", None),
        is_archive=bool(getattr(row, "is_archive", False)),
        archive_format=(getattr(row, "archive_format", None) or "none"),  # type: ignore[arg-type]
        bundle_mode=getattr(row, "bundle_mode", None),  # type: ignore[arg-type]
    )


def force_gateway(row: FileObject) -> bool:
    return bool(
        (getattr(row, "compression", "none") or "none") != "none"
        or getattr(row, "is_archive", False)
    )


def cache_control(row: FileObject) -> str:
    return "public, max-age=3600" if row.visibility == VISIBILITY_PUBLIC else "private, no-store"


def _parse_range_spec(value: str, size_bytes: int) -> tuple[int, int, int] | None:
    try:
        spec = value.removeprefix("bytes=")
        first, last = spec.split("-", 1)
        if first == "":
            start = max(size_bytes - int(last), 0)
        else:
            start = int(first)
        end = int(last) if first != "" and last else size_bytes - 1
        end = min(end, size_bytes - 1)
    except (ValueError, IndexError):
        return None
    if start >= size_bytes or start > end:
        return None
    return start, end, 206


def parse_byte_range(value: str | None, size_bytes: int) -> tuple[int, int, int]:
    fallback = (0, max(size_bytes - 1, 0), 200)
    if not value or not value.startswith("bytes="):
        return fallback
    return _parse_range_spec(value, size_bytes) or fallback


def safe_zip_name(filename: str) -> str:
    return filename if filename.lower().endswith(".zip") else f"{filename}.zip"


def iter_temp_file(path: str) -> Iterator[bytes]:
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
    finally:
        from pathlib import Path

        Path(path).unlink(missing_ok=True)


def download_disposition(filename: str) -> str:
    return f'attachment; filename="{filename}"'


def format_status(format_value: Literal["original", "stored", "zip"]) -> str:
    return format_value
