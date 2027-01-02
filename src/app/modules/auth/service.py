from datetime import timedelta

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.constants import CSRF_COOKIE_NAME, CSRF_HEADER, SESSION_COOKIE_NAME
from app.core.csrf import validate_admin_csrf
from app.core.errors import AppError
from app.core.logging import logger, user_id_ctx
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


async def bootstrap(
    db: AsyncSession, *, email: str, password: str, bootstrap_token: str | None
) -> tuple[Admin, str, str, int]:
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
    await db.flush()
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
    await db.refresh(admin)
    return admin, token, csrf, settings.admin_session_ttl_seconds


async def login(db: AsyncSession, *, email: str, password: str) -> tuple[Admin, str, str, int]:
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
    return admin, token, csrf, settings.admin_session_ttl_seconds


async def logout(db: AsyncSession, request: Request) -> None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise AppError("UNAUTHORIZED")
    session = await get_session_by_hash(db, hash_token(token))
    if not session or session.revoked_at is not None or session.expires_at <= utc_now():
        raise AppError("UNAUTHORIZED")
    validate_admin_csrf(
        method=request.method,
        origin=request.headers.get("origin"),
        request_scheme=request.url.scheme,
        request_netloc=request.url.netloc,
        csrf_cookie=request.cookies.get(CSRF_COOKIE_NAME),
        csrf_header=request.headers.get(CSRF_HEADER),
        session_csrf=session.csrf_token,
    )
    session.revoked_at = utc_now()
    await db.commit()


async def current_admin(db: AsyncSession, request: Request) -> Admin:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise AppError("UNAUTHORIZED")
    session = await get_session_by_hash(db, hash_token(token))
    if not session or session.revoked_at is not None or session.expires_at <= utc_now():
        raise AppError("UNAUTHORIZED")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        validate_admin_csrf(
            method=request.method,
            origin=request.headers.get("origin"),
            request_scheme=request.url.scheme,
            request_netloc=request.url.netloc,
            csrf_cookie=request.cookies.get(CSRF_COOKIE_NAME),
            csrf_header=request.headers.get(CSRF_HEADER),
            session_csrf=session.csrf_token,
        )
    admin = await get_admin(db, session.admin_id)
    if not admin or not admin.is_active:
        raise AppError("UNAUTHORIZED")
    request.state.admin_id = admin.id
    user_id_ctx.set(admin.id)
    logger.info("admin_authenticated", extra={"extra_fields": {"admin_id": admin.id}})
    return admin
