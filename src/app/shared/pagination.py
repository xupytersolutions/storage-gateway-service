from __future__ import annotations

from dataclasses import dataclass

from fastapi import Query

from app.core.config import settings


@dataclass(frozen=True)
class PageParams:
    skip: int
    limit: int
    search: str | None
    filters: dict[str, str]
    sort: str | None


def parse_filters(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    parsed: dict[str, str] = {}
    for part in raw.split(","):
        key, sep, value = part.partition(":")
        if sep and key.strip():
            parsed[key.strip().lower()] = value.strip()
    return parsed


async def page_params(
    skip: int = Query(0, ge=0),
    limit: int | None = Query(None, ge=1),
    page: int | None = Query(None, ge=1),
    size: int | None = Query(None, ge=1),
    search: str | None = Query(None, max_length=200),
    filter: str | None = Query(None, max_length=500),  # noqa: A002
    sort: str | None = Query(None, max_length=100),
) -> PageParams:
    effective_limit = limit if limit is not None else (size or settings.default_page_size)
    effective_limit = min(effective_limit, settings.max_page_size)
    if page is not None:
        effective_size = min(size or effective_limit, settings.max_page_size)
        effective_limit = effective_size
        effective_skip = (page - 1) * effective_size
    else:
        effective_skip = skip
    return PageParams(
        skip=effective_skip,
        limit=effective_limit,
        search=search.strip() if search and search.strip() else None,
        filters=parse_filters(filter),
        sort=sort.strip() if sort and sort.strip() else None,
    )


def sort_spec(
    page: PageParams,
    *,
    default: str,
    allowed: set[str],
    default_desc: bool = False,
) -> tuple[str, bool]:
    raw = page.sort
    if raw:
        descending = raw.startswith("-")
        field = raw[1:] if descending else raw
        if field in allowed:
            return field, descending
    return default, default_desc
