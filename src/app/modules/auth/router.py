from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.modules.auth.schemas import AdminOut, BootstrapRequest, LoginRequest
from app.modules.auth.service import bootstrap, current_admin, login, logout
from app.shared.envelope import envelope

router = APIRouter(prefix="/admin", tags=["admin-auth"])


@router.post("/bootstrap")
async def bootstrap_admin(
    request: Request,
    payload: BootstrapRequest,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
    x_bootstrap_token: str | None = Header(default=None, alias="X-Bootstrap-Token"),
):
    admin = await bootstrap(
        db, email=str(payload.email), password=payload.password, bootstrap_token=x_bootstrap_token
    )
    return envelope(
        request,
        AdminOut(id=admin.id, email=admin.email, is_active=admin.is_active),
        status_code=201,
    )


@router.post("/login")
async def login_admin(
    request: Request,
    response: Response,
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    admin = await login(db, response, email=str(payload.email), password=payload.password)
    return envelope(request, AdminOut(id=admin.id, email=admin.email, is_active=admin.is_active))


@router.post("/logout")
async def logout_admin(
    request: Request, response: Response, db: AsyncSession = Depends(get_db_session)  # noqa: B008
):
    await logout(db, request, response)
    return envelope(request, {"ok": True})


@router.get("/session")
async def session_admin(request: Request, db: AsyncSession = Depends(get_db_session)):  # noqa: B008
    admin = await current_admin(db, request)
    return envelope(request, AdminOut(id=admin.id, email=admin.email, is_active=admin.is_active))
