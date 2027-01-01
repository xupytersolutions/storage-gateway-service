from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.core.constants import RETENTION_KEEP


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
    compression: Literal["none", "gzip", "zstd"] = "none"
    original_size_bytes: int | None = None
    original_sha256: str | None = None
    is_archive: bool = False
    archive_format: Literal["none", "zip"] = "none"
    bundle_mode: Literal["archive", "each"] | None = None


class FileUploadResponse(FileOut):
    pass


class UploadUrlCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=1024)
    content_types: list[str] = Field(min_length=1, max_length=20)
    max_size_bytes: int = Field(ge=1)
    expires_in_seconds: int | None = Field(default=None, ge=60)
    visibility: Literal["private", "public"] = "private"
    on_duplicate: Literal["allow", "reuse", "reject"] = "reject"
    retention_mode: Literal["keep", "expires_at", "idle"] = RETENTION_KEEP
    idle_days: int | None = Field(default=None, ge=1)
    compression: Literal["none", "gzip", "zstd"] = "none"
    archive_format: Literal["none", "zip"] = "none"
    bundle_mode: Literal["archive", "each"] | None = None


class UploadUrlOut(BaseModel):
    id: str
    application_id: str
    upload_url: str
    token_expires_at: datetime
    max_size_bytes: int
    content_types: list[str]
    filename: str
    visibility: Literal["private", "public"]
    status: str
    compression: Literal["none", "gzip", "zstd"] = "none"
    archive_format: Literal["none", "zip"] = "none"
    bundle_mode: Literal["archive", "each"] | None = None


class BundleDownloadRequest(BaseModel):
    file_ids: list[str] = Field(min_length=1, max_length=100)
    filename: str | None = Field(default=None, max_length=255)
