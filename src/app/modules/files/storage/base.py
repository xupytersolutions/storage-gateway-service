from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import BinaryIO, Protocol


class StorageError(Exception):
    pass


@dataclass(frozen=True)
class StoredObject:
    key: str
    size_bytes: int


class StorageAdapter(Protocol):
    name: str

    async def upload(
        self, *, key: str, source: BinaryIO, content_type: str | None, size_bytes: int
    ) -> None: ...
    def download(
        self, *, key: str, start: int = 0, end: int | None = None, chunk_size: int = 64 * 1024
    ) -> AsyncIterator[bytes]: ...
    async def delete(self, *, key: str) -> None: ...
    async def get_url(self, *, key: str, expires_in_seconds: int) -> str | None: ...
    async def health_check(self) -> bool: ...
