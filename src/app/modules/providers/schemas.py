from datetime import datetime

from pydantic import BaseModel, Field


class ProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    type: str = Field(pattern="^(filesystem|s3|backblaze)$")
    enabled: bool = True
    priority: int = 100
    config: dict[str, object] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)
    max_file_size_bytes: int | None = Field(default=None, ge=1)
    max_total_bytes: int | None = Field(default=None, ge=1)


class ProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None
    priority: int | None = None
    config: dict[str, object] | None = None
    secrets: dict[str, str] | None = None
    max_file_size_bytes: int | None = Field(default=None, ge=1)
    max_total_bytes: int | None = Field(default=None, ge=1)


class ProviderOut(BaseModel):
    id: str
    name: str
    type: str
    enabled: bool
    priority: int
    config: dict[str, object]
    max_file_size_bytes: int | None
    max_total_bytes: int | None
    health_status: str
    last_health_at: datetime | None = None
