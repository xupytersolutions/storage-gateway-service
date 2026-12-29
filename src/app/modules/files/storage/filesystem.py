from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from app.modules.files.storage.base import StorageError


class FilesystemStorage:
    name = "filesystem"

    def __init__(self, base_path: str):
        self.base_path = Path(base_path)
        self.base_path.mkdir(parents=True, exist_ok=True)

    def _resolve(self, key: str) -> Path:
        path = (self.base_path / key).resolve()
        base = self.base_path.resolve()
        if base not in path.parents and path != base:
            raise StorageError("Invalid storage key")
        return path

    async def upload(
        self, *, key: str, source: Any, content_type: str | None, size_bytes: int
    ) -> None:
        path = self._resolve(key)
        path.parent.mkdir(parents=True, exist_ok=True)

        def _write() -> None:
            source.seek(0)
            with path.open("wb") as f:
                while chunk := source.read(64 * 1024):
                    f.write(chunk)

        try:
            await asyncio.to_thread(_write)
        except OSError as e:
            raise StorageError(str(e)) from e

    async def download(
        self, *, key: str, start: int = 0, end: int | None = None, chunk_size: int = 64 * 1024
    ) -> AsyncIterator[bytes]:
        path = self._resolve(key)
        if not path.exists():
            raise FileNotFoundError(key)
        f = await asyncio.to_thread(path.open, "rb")
        remaining = None if end is None else end - start + 1
        try:
            if start:
                await asyncio.to_thread(f.seek, start)
            while remaining is None or remaining > 0:
                n = chunk_size if remaining is None else min(chunk_size, remaining)
                chunk = await asyncio.to_thread(f.read, n)
                if not chunk:
                    break
                if remaining is not None:
                    remaining -= len(chunk)
                yield chunk
        finally:
            await asyncio.to_thread(f.close)

    async def delete(self, *, key: str) -> None:
        path = self._resolve(key)
        try:
            await asyncio.to_thread(path.unlink)
        except FileNotFoundError:
            return
        except OSError as e:
            raise StorageError(str(e)) from e

    async def get_url(self, *, key: str, expires_in_seconds: int) -> str | None:
        return None

    async def health_check(self) -> bool:
        return self.base_path.exists()
