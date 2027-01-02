from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.modules.auth.service import current_admin
from app.modules.overview.service import get_overview
from app.shared.envelope import envelope

router = APIRouter(prefix="/admin/overview", tags=["admin-overview"])


@router.get("")
async def overview(
    request: Request,
    skip: int = 0,
    limit: int = 50,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    skip = max(0, skip)
    limit = min(max(1, limit), 100)
    payload, application_total = await get_overview(db, skip=skip, limit=limit)
    return envelope(
        request,
        payload,
        total=application_total,
        skip=skip,
        limit=limit,
    )
