from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME
from app.db.session import get_db_session
from app.modules.auth.schemas import AdminOut, BootstrapRequest, LoginRequest
from app.modules.auth.service import bootstrap, current_admin, login, logout
from app.shared.envelope import envelope

router = APIRouter(prefix="/admin", tags=["admin-auth"])


@router.post("/bootstrap")
async def bootstrap_admin(
    request: Request,
    response: Response,
    payload: BootstrapRequest,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
    x_bootstrap_token: str | None = Header(default=None, alias="X-Bootstrap-Token"),
):
    admin, token, csrf, max_age = await bootstrap(
        db, email=str(payload.email), password=payload.password, bootstrap_token=x_bootstrap_token
    )
    resp = envelope(
        request,
        AdminOut(id=admin.id, email=admin.email, is_active=admin.is_active),
        status_code=201,
    )
    from app.core.config import settings
    from app.core.constants import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME

    resp.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        httponly=True,
        secure=settings.admin_cookie_secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )
    resp.set_cookie(
        CSRF_COOKIE_NAME,
        csrf,
        httponly=False,
        secure=settings.admin_cookie_secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )
    return resp


@router.post("/login")
async def login_admin(
    request: Request,
    response: Response,
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    admin, token, csrf, max_age = await login(
        db, email=str(payload.email), password=payload.password
    )
    resp = envelope(request, AdminOut(id=admin.id, email=admin.email, is_active=admin.is_active))
    from app.core.config import settings
    from app.core.constants import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME

    resp.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        httponly=True,
        secure=settings.admin_cookie_secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )
    resp.set_cookie(
        CSRF_COOKIE_NAME,
        csrf,
        httponly=False,
        secure=settings.admin_cookie_secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )
    return resp


@router.post("/logout")
async def logout_admin(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db_session),  # noqa: B008
):
    await logout(db, request)
    resp = envelope(request, {"ok": True})
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(CSRF_COOKIE_NAME, path="/")
    return resp


@router.get("/session")
async def session_admin(request: Request, db: AsyncSession = Depends(get_db_session)):  # noqa: B008
    admin = await current_admin(db, request)
    return envelope(request, AdminOut(id=admin.id, email=admin.email, is_active=admin.is_active))
