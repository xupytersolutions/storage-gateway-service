from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.core.constants import (
    RETENTION_KEEP,
)


class Retention(BaseModel):
    mode: Literal["keep", "expires_at", "idle"] = RETENTION_KEEP
    expires_at: datetime | None = None
    idle_days: int | None = None


class FileOut(BaseModel):
    id: str
    application_id: str
    filename: str
    content_type: str | None
    size_bytes: int
    sha256: str
    provider: str
    visibility: Literal["private", "public"]
    status: str
    deduped: bool = False
    retention: Retention
    last_accessed_at: datetime | None
    created_at: datetime
    url: str | None = None
    download_url: str


class FileUploadResponse(FileOut):
    pass
