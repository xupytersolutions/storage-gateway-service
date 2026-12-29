from datetime import timedelta

from fastapi import Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import CSRF_COOKIE_NAME, CSRF_HEADER, SESSION_COOKIE_NAME
from app.core.errors import AppError
from app.core.security import hash_password, hash_token, new_token, verify_password
from app.db.models import Admin, AdminSession
from app.modules.auth.repository import (
    admin_count,
    get_admin,
    get_admin_by_email,
    get_session_by_hash,
)
from app.shared.ids import new_id
from app.shared.time import utc_now


def _cookie_kwargs(*, max_age: int) -> dict[str, object]:
    return {
        "httponly": True,
        "secure": settings.admin_cookie_secure,
        "samesite": "lax",
        "max_age": max_age,
        "path": "/",
    }


async def bootstrap(
    db: AsyncSession, *, email: str, password: str, bootstrap_token: str | None
) -> Admin:
    if settings.bootstrap_token:
        if not bootstrap_token or bootstrap_token != settings.bootstrap_token:
            raise AppError("BOOTSTRAP_TOKEN_INVALID")
    if await admin_count(db) > 0:
        raise AppError("ADMIN_EXISTS")
    admin = Admin(
        id=new_id(),
        email=email.lower().strip(),
        password_hash=hash_password(password),
        is_active=True,
        created_at=utc_now(),
    )
    db.add(admin)
    await db.commit()
    await db.refresh(admin)
    return admin


async def login(db: AsyncSession, response: Response, *, email: str, password: str) -> Admin:
    admin = await get_admin_by_email(db, email)
    if not admin or not admin.is_active or not verify_password(password, admin.password_hash):
        raise AppError("INVALID_CREDENTIALS")
    token = new_token()
    csrf = new_token(24)
    session = AdminSession(
        id=new_id(),
        admin_id=admin.id,
        token_hash=hash_token(token),
        csrf_token=csrf,
        expires_at=utc_now() + timedelta(seconds=settings.admin_session_ttl_seconds),
        created_at=utc_now(),
    )
    admin.last_login_at = utc_now()
    db.add(session)
    await db.commit()
    response.set_cookie(
        SESSION_COOKIE_NAME, token, **_cookie_kwargs(max_age=settings.admin_session_ttl_seconds)
    )
    response.set_cookie(
        CSRF_COOKIE_NAME,
        csrf,
        httponly=False,
        secure=settings.admin_cookie_secure,
        samesite="lax",
        max_age=settings.admin_session_ttl_seconds,
        path="/",
    )
    return admin


async def logout(db: AsyncSession, request: Request, response: Response) -> None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        session = await get_session_by_hash(db, hash_token(token))
        if session and session.revoked_at is None:
            session.revoked_at = utc_now()
            await db.commit()
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")


async def current_admin(db: AsyncSession, request: Request) -> Admin:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise AppError("UNAUTHORIZED")
    session = await get_session_by_hash(db, hash_token(token))
    if not session or session.revoked_at is not None or session.expires_at <= utc_now():
        raise AppError("UNAUTHORIZED")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        header = request.headers.get(CSRF_HEADER)
        cookie = request.cookies.get(CSRF_COOKIE_NAME)
        if not header or not cookie or header != cookie or header != session.csrf_token:
            raise AppError("CSRF_INVALID")
    admin = await get_admin(db, session.admin_id)
    if not admin or not admin.is_active:
        raise AppError("UNAUTHORIZED")
    request.state.admin_id = admin.id
    return admin
