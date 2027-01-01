from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import STATUS_ACTIVE
from app.core.errors import AppError
from app.db.models import Application, FileObject


async def get_scoped_file(db: AsyncSession, *, app: Application, file_id: str) -> FileObject:
    row = await db.get(FileObject, file_id)
    if not row or row.application_id != app.id or row.status != STATUS_ACTIVE:
        raise AppError("FILE_NOT_FOUND")
    return row
