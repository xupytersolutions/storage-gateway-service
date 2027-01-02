from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.modules.auth.service import current_admin
from app.modules.overview.period import resolve_period
from app.modules.overview.service import get_application_overview, get_overview
from app.shared.envelope import envelope

router = APIRouter(prefix="/admin/overview", tags=["admin-overview"])
PeriodFrom = Annotated[datetime | None, Query(alias="from")]
PeriodTo = Annotated[datetime | None, Query()]


@router.get("")
async def overview(
    request: Request,
    skip: int = 0,
    limit: int = 50,
    from_: PeriodFrom = None,
    to: PeriodTo = None,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    skip = max(0, skip)
    limit = min(max(1, limit), 100)
    start, end = resolve_period(from_, to)
    payload, application_total = await get_overview(
        db, skip=skip, limit=limit, start=start, end=end
    )
    return envelope(
        request,
        payload,
        total=application_total,
        skip=skip,
        limit=limit,
    )


@router.get("/applications/{application_id}")
async def application_overview(
    application_id: str,
    request: Request,
    from_: PeriodFrom = None,
    to: PeriodTo = None,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await current_admin(db, request)
    start, end = resolve_period(from_, to)
    payload = await get_application_overview(
        db, application_id=application_id, start=start, end=end
    )
    return envelope(request, payload)
