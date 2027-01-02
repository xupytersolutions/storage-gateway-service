from __future__ import annotations

from collections.abc import Awaitable, Callable

from secure import PermissionsPolicy, ReferrerPolicy, Secure, XContentTypeOptions, XFrameOptions
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

frame_options = XFrameOptions()
frame_options.deny()

referrer_policy = ReferrerPolicy()
referrer_policy.strict_origin_when_cross_origin()

permissions_policy = PermissionsPolicy()
permissions_policy.camera("()")
permissions_policy.microphone("()")
permissions_policy.geolocation("()")

secure_headers = Secure(
    xcto=XContentTypeOptions(),
    xfo=frame_options,
    referrer=referrer_policy,
    permissions=permissions_policy,
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in secure_headers.headers.items():
            response.headers.setdefault(name, value)
        if request.url.scheme == "https":
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response
