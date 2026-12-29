from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db.models import ApiKey, Application
from app.db.session import get_db_session
from app.modules.applications.service import authenticate_api_key, require_scope


async def app_context(
    request: Request,
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
) -> tuple[ApiKey, Application]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AppError("UNAUTHORIZED")
    token = authorization.split(" ", 1)[1].strip()
    key, app = await authenticate_api_key(db, token)
    request.state.application_id = app.id
    request.state.api_key_id = key.id
    return key, app


def require_file_scope(scope: str):
    async def dep(ctx: tuple[ApiKey, Application] = Depends(app_context)):  # noqa: B008
        key, app = ctx
        require_scope(key, scope)
        return key, app

    return dep
