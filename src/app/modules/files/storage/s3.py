# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from boto3.session import Session  # type: ignore[reportMissingTypeStubs]

from app.core.logging import correlation_id_ctx, request_id_ctx
from app.modules.files.storage.base import StorageError


def _inject_correlation_headers(request: Any, **_: Any) -> None:
    correlation_id = correlation_id_ctx.get()
    if correlation_id:
        request.headers["X-Correlation-ID"] = correlation_id
    request_id = request_id_ctx.get()
    if request_id:
        request.headers["X-Request-ID"] = request_id


class S3Storage:
    name = "s3"

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str | None,
        region: str,
        access_key_id: str,
        secret_access_key: str,
    ):
        if not bucket:
            raise StorageError("S3 bucket is required")
        session = Session(
            aws_access_key_id=access_key_id or None,
            aws_secret_access_key=secret_access_key or None,
            region_name=region or "us-east-1",
        )
        self.bucket = bucket
        self.client: Any = session.client("s3", endpoint_url=endpoint_url or None)
        self.client.meta.events.register("before-send.s3.*", _inject_correlation_headers)

    async def upload(
        self, *, key: str, source: Any, content_type: str | None, size_bytes: int
    ) -> None:
        extra = {"ContentType": content_type} if content_type else {}

        def _up() -> None:
            source.seek(0)
            self.client.upload_fileobj(source, self.bucket, key, ExtraArgs=extra)

        try:
            await asyncio.to_thread(_up)
        except Exception as e:
            raise StorageError(str(e)) from e

    async def download(
        self, *, key: str, start: int = 0, end: int | None = None, chunk_size: int = 64 * 1024
    ) -> AsyncIterator[bytes]:
        kwargs: dict[str, Any] = {"Bucket": self.bucket, "Key": key}
        if start > 0 or end is not None:
            kwargs["Range"] = f"bytes={start}-{'' if end is None else end}"
        try:
            resp = await asyncio.to_thread(self.client.get_object, **kwargs)  # type: ignore[reportUnknownMemberType,reportUnknownArgumentType]
        except Exception as e:
            raise StorageError(str(e)) from e
        body = resp["Body"]
        try:
            while True:
                chunk = await asyncio.to_thread(body.read, chunk_size)
                if not chunk:
                    break
                yield chunk
        finally:
            await asyncio.to_thread(body.close)  # type: ignore[reportUnknownMemberType,reportUnknownArgumentType]

    async def delete(self, *, key: str) -> None:
        try:
            await asyncio.to_thread(self.client.delete_object, Bucket=self.bucket, Key=key)  # type: ignore[reportUnknownMemberType,reportUnknownArgumentType]
        except Exception as e:
            raise StorageError(str(e)) from e

    async def get_url(self, *, key: str, expires_in_seconds: int) -> str | None:
        try:
            return await asyncio.to_thread(
                self.client.generate_presigned_url,  # type: ignore[reportUnknownMemberType,reportUnknownArgumentType]
                "get_object",
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=expires_in_seconds,
            )
        except Exception:
            return None

    async def health_check(self) -> bool:
        try:
            await asyncio.to_thread(self.client.head_bucket, Bucket=self.bucket)  # type: ignore[reportUnknownMemberType,reportUnknownArgumentType]
            return True
        except Exception:
            return False
