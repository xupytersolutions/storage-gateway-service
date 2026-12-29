from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.constants import HTTP_STATUS_ERROR_CODES
from app.core.error_registry import ERROR_REGISTRY
from app.core.logging import logger


@dataclass(frozen=True)
class ErrorItem:
    code: str
    message: str
    field: str | None = None


class AppError(Exception):
    def __init__(
        self,
        code: str,
        *,
        message: str | None = None,
        errors: list[ErrorItem] | None = None,
    ) -> None:
        spec = ERROR_REGISTRY.get(code) or ERROR_REGISTRY["INTERNAL_ERROR"]
        self.code = code if code in ERROR_REGISTRY else "INTERNAL_ERROR"
        self.message = message or spec.message
        self.status_code = spec.status_code
        self.status = spec.status
        self.errors = errors
        super().__init__(self.message)


def error_content(
    code: str,
    message: str,
    status: str,
    errors: list[ErrorItem] | None = None,
) -> dict[str, Any]:
    items = errors or [ErrorItem(code=code, message=message)]
    return {
        "data": {"errors": [jsonable_encoder(item) for item in items]},
        "status": status,
    }


def _request_id(request: Request) -> str:
    value = getattr(request.state, "request_id", "")
    return value if isinstance(value, str) else ""


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_content(exc.code, exc.message, exc.status, exc.errors),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = [
            ErrorItem(
                code="VALIDATION_ERROR",
                message=str(err.get("msg", "Invalid value")),
                field=".".join(str(part) for part in err.get("loc", [])),
            )
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=error_content(
                "VALIDATION_ERROR", "Validation failed", "validation_error", errors
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = HTTP_STATUS_ERROR_CODES.get(exc.status_code, "INTERNAL_ERROR")
        spec = ERROR_REGISTRY[code]
        return JSONResponse(
            status_code=exc.status_code, content=error_content(code, spec.message, spec.status)
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception(
            "unhandled_error method=%s path=%s request_id=%s",
            request.method,
            request.url.path,
            _request_id(request),
        )
        return JSONResponse(
            status_code=500,
            content=error_content("INTERNAL_ERROR", "Internal server error", "internal_error"),
        )
