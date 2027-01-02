from dataclasses import dataclass


@dataclass(frozen=True)
class ErrorSpec:
    message: str
    status_code: int
    status: str


ERROR_REGISTRY: dict[str, ErrorSpec] = {
    "VALIDATION_ERROR": ErrorSpec("Validation failed", 422, "validation_error"),
    "UNAUTHORIZED": ErrorSpec("Authentication required", 401, "unauthorized"),
    "INVALID_CREDENTIALS": ErrorSpec("Invalid email or password", 401, "unauthorized"),
    "API_KEY_INVALID": ErrorSpec("Invalid API key", 401, "unauthorized"),
    "API_KEY_SCOPE_DENIED": ErrorSpec("API key missing required scope", 403, "forbidden"),
    "APPLICATION_DISABLED": ErrorSpec("Application is disabled", 403, "forbidden"),
    "CSRF_INVALID": ErrorSpec("Missing or invalid CSRF token", 403, "forbidden"),
    "BOOTSTRAP_TOKEN_INVALID": ErrorSpec("Invalid bootstrap token", 403, "forbidden"),
    "ADMIN_EXISTS": ErrorSpec("Admin already initialized", 409, "conflict"),
    "APPLICATION_SLUG_CONFLICT": ErrorSpec("Application slug already exists", 409, "conflict"),
    "APPLICATION_NOT_FOUND": ErrorSpec("Application not found", 404, "not_found"),
    "API_KEY_NOT_FOUND": ErrorSpec("API key not found", 404, "not_found"),
    "PROVIDER_NOT_FOUND": ErrorSpec("Provider not found", 404, "not_found"),
    "PROVIDER_NAME_CONFLICT": ErrorSpec("Provider name already exists", 409, "conflict"),
    "PROVIDER_NOT_CONFIGURED": ErrorSpec("No storage provider configured", 400, "bad_request"),
    "PROVIDER_UNAVAILABLE": ErrorSpec(
        "No eligible storage provider available", 503, "service_unavailable"
    ),
    "PROVIDER_QUOTA_EXCEEDED": ErrorSpec(
        "No eligible provider has quota", 507, "insufficient_storage"
    ),
    "FILE_TOO_LARGE": ErrorSpec("File exceeds maximum allowed size", 413, "payload_too_large"),
    "FILE_NOT_FOUND": ErrorSpec("File not found", 404, "not_found"),
    "FILE_DUPLICATE": ErrorSpec("File content already exists", 409, "conflict"),
    "PUBLIC_FILES_DISABLED": ErrorSpec(
        "Public files are disabled for this application", 403, "forbidden"
    ),
    "UPLOAD_URL_NOT_FOUND": ErrorSpec("Upload URL not found", 404, "not_found"),
    "UPLOAD_URL_EXPIRED": ErrorSpec("Upload URL has expired", 410, "gone"),
    "UPLOAD_URL_CONSUMED": ErrorSpec("Upload URL has already been used", 429, "too_many_requests"),
    "UPLOAD_URL_BUSY": ErrorSpec("Upload is currently in progress", 409, "conflict"),
    "UPLOAD_CONTENT_TYPE_NOT_ALLOWED": ErrorSpec(
        "Content type not allowed for this upload URL", 415, "unsupported_media_type"
    ),
    "UPLOAD_SIZE_MISMATCH": ErrorSpec("Upload size is not allowed", 413, "payload_too_large"),
    "NOT_FOUND": ErrorSpec("Resource not found", 404, "not_found"),
    "METHOD_NOT_ALLOWED": ErrorSpec("Method not allowed", 405, "method_not_allowed"),
    "RATE_LIMITED": ErrorSpec("Too many requests", 429, "too_many_requests"),
    "INTERNAL_ERROR": ErrorSpec("Internal server error", 500, "internal_error"),
}
