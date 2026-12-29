from pydantic import BaseModel, Field


class ApplicationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    allow_public_files: bool = False


class ApplicationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    status: str | None = Field(default=None, pattern="^(active|disabled)$")
    allow_public_files: bool | None = None


class ApplicationOut(BaseModel):
    id: str
    name: str
    slug: str
    status: str
    allow_public_files: bool


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    scopes: list[str] = Field(default_factory=list)


class ApiKeyOut(BaseModel):
    id: str
    application_id: str
    name: str
    key_prefix: str
    scopes: list[str]
    status: str


class ApiKeyCreatedOut(ApiKeyOut):
    key: str
