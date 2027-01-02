import asyncio

from sqlalchemy import text

from app.config import settings
from app.core.logging import logger
from app.db.session import engine


async def check_database() -> bool:
    try:
        async with asyncio.timeout(settings.ready_timeout_seconds):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:
        logger.warning(
            "readiness database check failed",
            extra={"extra_fields": {"error_type": type(exc).__name__}},
        )
        return False


async def readiness_status() -> tuple[bool, dict[str, str]]:
    database_ok = await check_database()
    checks = {"database": "ok" if database_ok else "error"}
    return all(value == "ok" for value in checks.values()), checks
