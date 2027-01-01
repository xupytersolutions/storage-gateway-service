from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import FILE_SCOPES, STATUS_ACTIVE, STATUS_REVOKED
from app.core.errors import AppError
from app.core.security import api_key_prefix, generate_api_key, hash_token
from app.db.models import ApiKey, Application
from app.shared.ids import new_id
from app.shared.pagination import PageParams, sort_spec
from app.shared.time import utc_now


def _slugify(name: str) -> str:
    out = "".join(ch.lower() if ch.isalnum() else "-" for ch in name).strip("-")
    while "--" in out:
        out = out.replace("--", "-")
    return out[:120] or f"app-{new_id().lower()[:8]}"


async def list_applications(
    db: AsyncSession,
    *,
    page: PageParams,
    status: str | None = None,
) -> tuple[list[Application], int]:
    search = page.search
    status = status or page.filters.get("status")
    stmt = select(Application)
    count_stmt = select(func.count()).select_from(Application)
    if search:
        pattern = f"%{search.strip()}%"
        condition = Application.name.ilike(pattern) | Application.slug.ilike(pattern)
        stmt = stmt.where(condition)
        count_stmt = count_stmt.where(condition)
    if status:
        stmt = stmt.where(Application.status == status)
        count_stmt = count_stmt.where(Application.status == status)
    total = int(await db.scalar(count_stmt) or 0)
    columns = {
        "name": Application.name,
        "slug": Application.slug,
        "status": Application.status,
        "created_at": Application.created_at,
        "updated_at": Application.updated_at,
    }
    field, descending = sort_spec(
        page, default="created_at", allowed=set(columns), default_desc=True
    )
    column = columns.get(field, Application.created_at)
    ordering = column.desc() if descending else column.asc()
    res = await db.execute(stmt.order_by(ordering).offset(page.skip).limit(page.limit))
    return list(res.scalars().all()), total


async def create_application(
    db: AsyncSession, *, name: str, allow_public_files: bool, admin_id: str | None
) -> Application:
    slug = _slugify(name)
    base = slug
    i = 2
    while await db.scalar(select(Application.id).where(Application.slug == slug)):
        slug = f"{base}-{i}"[:120]
        i += 1
    now = utc_now()
    app = Application(
        id=new_id(),
        name=name.strip(),
        slug=slug,
        status=STATUS_ACTIVE,
        allow_public_files=allow_public_files,
        created_by_admin_id=admin_id,
        created_at=now,
        updated_at=now,
    )
    db.add(app)
    await db.commit()
    await db.refresh(app)
    return app


async def get_application(db: AsyncSession, app_id: str) -> Application:
    app = await db.get(Application, app_id)
    if not app:
        raise AppError("APPLICATION_NOT_FOUND")
    return app


async def update_application(
    db: AsyncSession,
    app_id: str,
    *,
    name: str | None,
    status: str | None,
    allow_public_files: bool | None,
) -> Application:
    app = await get_application(db, app_id)
    if name is not None:
        app.name = name.strip()
    if status is not None:
        app.status = status
    if allow_public_files is not None:
        app.allow_public_files = allow_public_files
    app.updated_at = utc_now()
    await db.commit()
    await db.refresh(app)
    return app


def _normalize_scopes(scopes: list[str]) -> list[str]:
    out = sorted({s.strip() for s in scopes if s.strip()})
    unknown = [s for s in out if s not in FILE_SCOPES]
    if unknown or not out:
        raise AppError("VALIDATION_ERROR", message=f"Invalid scopes: {unknown or 'empty'}")
    return out


async def create_api_key(
    db: AsyncSession, *, app_id: str, name: str, scopes: list[str]
) -> tuple[ApiKey, str]:
    app = await get_application(db, app_id)
    if app.status != STATUS_ACTIVE:
        raise AppError("APPLICATION_DISABLED")
    scopes_n = _normalize_scopes(scopes)
    generated = generate_api_key()
    key = ApiKey(
        id=new_id(),
        application_id=app.id,
        name=name.strip(),
        key_prefix=generated.prefix,
        key_hash=generated.key_hash,
        scopes=scopes_n,
        status=STATUS_ACTIVE,
        created_at=utc_now(),
    )
    db.add(key)
    await db.commit()
    await db.refresh(key)
    return key, generated.plaintext


async def list_api_keys(
    db: AsyncSession,
    *,
    app_id: str,
    page: PageParams,
    status: str | None = None,
) -> tuple[list[ApiKey], int]:
    search = page.search
    status = status or page.filters.get("status")
    await get_application(db, app_id)
    stmt = select(ApiKey).where(ApiKey.application_id == app_id)
    count_stmt = select(func.count()).select_from(ApiKey).where(ApiKey.application_id == app_id)
    if search:
        pattern = f"%{search.strip()}%"
        condition = ApiKey.name.ilike(pattern) | ApiKey.key_prefix.ilike(pattern)
        stmt = stmt.where(condition)
        count_stmt = count_stmt.where(condition)
    if status:
        stmt = stmt.where(ApiKey.status == status)
        count_stmt = count_stmt.where(ApiKey.status == status)
    total = int(await db.scalar(count_stmt) or 0)
    columns = {
        "name": ApiKey.name,
        "status": ApiKey.status,
        "created_at": ApiKey.created_at,
        "last_used_at": ApiKey.last_used_at,
    }
    field, descending = sort_spec(
        page, default="created_at", allowed=set(columns), default_desc=True
    )
    column = columns.get(field, ApiKey.created_at)
    ordering = column.desc() if descending else column.asc()
    res = await db.execute(stmt.order_by(ordering).offset(page.skip).limit(page.limit))
    return list(res.scalars().all()), total


async def revoke_api_key(db: AsyncSession, *, app_id: str, key_id: str) -> ApiKey:
    key = await db.get(ApiKey, key_id)
    if not key or key.application_id != app_id:
        raise AppError("API_KEY_NOT_FOUND")
    if key.status != STATUS_REVOKED:
        key.status = STATUS_REVOKED
        key.revoked_at = utc_now()
        await db.commit()
        await db.refresh(key)
    return key


async def rotate_api_key(db: AsyncSession, *, app_id: str, key_id: str) -> tuple[ApiKey, str]:
    key = await db.get(ApiKey, key_id)
    if not key or key.application_id != app_id:
        raise AppError("API_KEY_NOT_FOUND")
    app = await get_application(db, app_id)
    if app.status != STATUS_ACTIVE:
        raise AppError("APPLICATION_DISABLED")
    if key.status != STATUS_ACTIVE:
        raise AppError("VALIDATION_ERROR", message="Only active API keys can be rotated")
    generated = generate_api_key()
    key.name = key.name
    key.key_prefix = generated.prefix
    key.key_hash = generated.key_hash
    key.last_used_at = None
    await db.commit()
    await db.refresh(key)
    return key, generated.plaintext


async def authenticate_api_key(db: AsyncSession, token: str) -> tuple[ApiKey, Application]:
    prefix = api_key_prefix(token)
    if not prefix:
        raise AppError("API_KEY_INVALID")
    res = await db.execute(
        select(ApiKey).where(ApiKey.key_prefix == prefix, ApiKey.status == STATUS_ACTIVE)
    )
    for key in res.scalars().all():
        # constant-time compare via hash compare
        if hash_token(token) == key.key_hash:
            app = await db.get(Application, key.application_id)
            if not app or app.status != STATUS_ACTIVE:
                raise AppError("APPLICATION_DISABLED")
            key.last_used_at = utc_now()
            await db.commit()
            return key, app
    raise AppError("API_KEY_INVALID")


def require_scope(key: ApiKey, scope: str) -> None:
    if scope not in (key.scopes or []):
        raise AppError("API_KEY_SCOPE_DENIED")
