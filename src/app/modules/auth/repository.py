from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Admin, AdminSession


async def get_admin_by_email(db: AsyncSession, email: str) -> Admin | None:
    res = await db.execute(select(Admin).where(Admin.email == email.lower().strip()))
    return res.scalar_one_or_none()


async def get_admin(db: AsyncSession, admin_id: str) -> Admin | None:
    return await db.get(Admin, admin_id)


async def admin_count(db: AsyncSession) -> int:
    res = await db.execute(select(Admin.id))
    return len(res.scalars().all())


async def get_session_by_hash(db: AsyncSession, token_hash: str) -> AdminSession | None:
    res = await db.execute(select(AdminSession).where(AdminSession.token_hash == token_hash))
    return res.scalar_one_or_none()
