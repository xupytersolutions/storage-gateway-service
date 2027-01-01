from __future__ import annotations

import os
import tempfile
import zipfile
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db.models import Application, FileObject, StorageProvider
from app.modules.files.common import resolve_file_url
from app.modules.files.service import get_scoped_file
from app.modules.files.storage.base import StorageAdapter
from app.modules.files.storage.factory import build_storage
from app.modules.files.transform import iter_decompressed


async def prepare_compressed_zip(adapter: StorageAdapter, row: FileObject, compression: str) -> str:
    filename = row.filename or row.id
    tmp = tempfile.NamedTemporaryFile(delete=False, prefix="sg-dlzip-", suffix=".zip")
    tmp_path = tmp.name
    tmp.close()
    raw_tmp = tempfile.NamedTemporaryFile(delete=False, prefix="sg-dlraw-")
    raw_path = raw_tmp.name
    raw_tmp.close()

    async def body_all() -> AsyncIterator[bytes]:
        async for chunk in adapter.download(key=row.storage_key, start=0, end=None):
            yield chunk

    try:
        with open(raw_path, "wb") as raw_file:
            async for chunk in iter_decompressed(body_all(), compression=compression):
                raw_file.write(chunk)
        with zipfile.ZipFile(
            tmp_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
        ) as archive:
            arc = getattr(row, "original_filename", None) or filename
            archive.write(raw_path, arcname=os.path.basename(arc))
    except Exception:
        for path in (raw_path, tmp_path):
            try:
                os.remove(path)
            except OSError:
                pass
        raise
    try:
        os.remove(raw_path)
    except OSError:
        pass
    return tmp_path


async def prepare_bundle_zip(
    db: AsyncSession,
    *,
    app: Application,
    file_ids: list[str],
    archive_name: str,
) -> str:
    tmp = tempfile.NamedTemporaryFile(delete=False, prefix="sg-bundle-", suffix=".zip")
    tmp_path = tmp.name
    tmp.close()
    try:
        with zipfile.ZipFile(
            tmp_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
        ) as archive:
            used: set[str] = set()
            for file_id in file_ids:
                row = await get_scoped_file(db, app=app, file_id=file_id)
                provider = (
                    await db.get(StorageProvider, row.provider_id) if row.provider_id else None
                )
                if not provider:
                    raise AppError("PROVIDER_NOT_FOUND")
                adapter = build_storage(provider)
                compression = getattr(row, "compression", "none") or "none"
                arc = os.path.basename(
                    getattr(row, "original_filename", None) or row.filename or row.id
                )
                base = arc
                n = 1
                while arc in used:
                    stem, ext = os.path.splitext(base)
                    arc = f"{stem}-{n}{ext}"
                    n += 1
                used.add(arc)
                raw_tmp = tempfile.NamedTemporaryFile(delete=False, prefix="sg-bentry-")
                raw_path = raw_tmp.name
                raw_tmp.close()
                try:

                    async def body_all(
                        adapter_arg: StorageAdapter = adapter, row_arg: FileObject = row
                    ) -> AsyncIterator[bytes]:
                        async for chunk in adapter_arg.download(
                            key=row_arg.storage_key, start=0, end=None
                        ):
                            yield chunk

                    with open(raw_path, "wb") as raw_file:
                        async for chunk in iter_decompressed(body_all(), compression=compression):
                            raw_file.write(chunk)
                    archive.write(raw_path, arcname=arc)
                finally:
                    try:
                        os.remove(raw_path)
                    except OSError:
                        pass
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise
    return tmp_path


async def resolve_for_row(db: AsyncSession, row: FileObject, *, force: bool = False) -> str | None:
    provider = await db.get(StorageProvider, row.provider_id) if row.provider_id else None
    return await resolve_file_url(
        provider,
        file_id=row.id,
        storage_key=row.storage_key,
        visibility=row.visibility,
        force_gateway=force,
    )
