from pydantic import BaseModel, Field

from app.core.config import settings


class Pagination(BaseModel):
    skip: int = Field(default=0, ge=0)
    limit: int = Field(default=settings.default_page_size, ge=1, le=settings.max_page_size)
