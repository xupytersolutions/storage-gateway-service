from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field


class Meta(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    request_id: str = Field(
        default="", validation_alias="requestId", serialization_alias="requestId"
    )
    correlation_id: str = Field(
        default="", validation_alias="correlationId", serialization_alias="correlationId"
    )
    total: int | None = None
    skip: int | None = None
    limit: int | None = None


def request_id(request: Request) -> str:
    value = getattr(request.state, "request_id", "")
    return value if isinstance(value, str) else ""


def correlation_id(request: Request) -> str:
    value = getattr(request.state, "correlation_id", "")
    return value if isinstance(value, str) else ""


def envelope(
    request: Request,
    data: object,
    *,
    status_code: int = 200,
    total: int | None = None,
    skip: int | None = None,
    limit: int | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    meta: dict[str, object] = {
        "requestId": request_id(request),
        "correlationId": correlation_id(request),
    }
    if total is not None:
        meta["total"] = total
    if skip is not None:
        meta["skip"] = skip
    if limit is not None:
        meta["limit"] = limit
    return JSONResponse(
        status_code=status_code,
        content=jsonable_encoder({"data": data, "meta": meta}, by_alias=True),
        headers=headers,
    )
