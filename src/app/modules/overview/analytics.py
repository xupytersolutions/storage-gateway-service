from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ApiRequestLog

SERVER_ERROR_STATUS = 500
RATE_LIMITED_STATUS = 429
P95_FRACTION = 0.95


def _is_postgres(db: AsyncSession) -> bool:
    bind = db.get_bind()
    dialect = getattr(bind, "dialect", None)
    return bool(getattr(dialect, "name", "") == "postgresql")


def _percentile_cont(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _shape_metrics(
    *,
    requests: int,
    server_errors: int,
    rate_limited: int,
    avg_latency: float | None,
    p95_latency: float | None,
) -> dict[str, object]:
    error_rate = server_errors / requests if requests else 0.0
    avg_value = round(avg_latency, 2) if avg_latency is not None else 0.0
    p95_value = round(p95_latency, 2) if p95_latency is not None else None
    return {
        "requests": requests,
        "server_errors": server_errors,
        "rate_limited": rate_limited,
        "error_rate": error_rate,
        "avg_latency_ms": avg_value,
        "p95_latency_ms": p95_value,
    }


def empty_metrics() -> dict[str, object]:
    return _shape_metrics(
        requests=0,
        server_errors=0,
        rate_limited=0,
        avg_latency=None,
        p95_latency=None,
    )


def _window_conditions(start: datetime, end: datetime, application_id: str | None) -> list[Any]:
    conditions: list[Any] = [
        ApiRequestLog.created_at >= start,
        ApiRequestLog.created_at <= end,
    ]
    if application_id is not None:
        conditions.append(ApiRequestLog.application_id == application_id)
    return conditions


def _postgres_aggregate_columns() -> list[Any]:
    return [
        func.count(ApiRequestLog.id).label("requests"),
        func.coalesce(
            func.sum(case((ApiRequestLog.status_code >= SERVER_ERROR_STATUS, 1), else_=0)), 0
        ).label("server_errors"),
        func.coalesce(
            func.sum(case((ApiRequestLog.status_code == RATE_LIMITED_STATUS, 1), else_=0)), 0
        ).label("rate_limited"),
        func.avg(ApiRequestLog.latency_ms).label("avg_latency"),
        func.percentile_cont(P95_FRACTION)
        .within_group(ApiRequestLog.latency_ms.asc())
        .label("p95_latency"),
    ]


def _shape_row(row: Any) -> dict[str, object]:
    avg_raw = getattr(row, "avg_latency", None)
    p95_raw = getattr(row, "p95_latency", None)
    return _shape_metrics(
        requests=int(getattr(row, "requests", 0) or 0),
        server_errors=int(getattr(row, "server_errors", 0) or 0),
        rate_limited=int(getattr(row, "rate_limited", 0) or 0),
        avg_latency=float(avg_raw) if avg_raw is not None else None,
        p95_latency=float(p95_raw) if p95_raw is not None else None,
    )


async def _postgres_metrics(db: AsyncSession, conditions: list[Any]) -> dict[str, object]:
    stmt = select(*_postgres_aggregate_columns()).where(*conditions)
    row = (await db.execute(stmt)).one()
    return _shape_row(row)


async def _portable_rows(
    db: AsyncSession, conditions: list[Any]
) -> list[tuple[str | None, int, float]]:
    stmt = select(
        ApiRequestLog.application_id,
        ApiRequestLog.status_code,
        ApiRequestLog.latency_ms,
    ).where(*conditions)
    rows = (await db.execute(stmt)).all()
    output: list[tuple[str | None, int, float]] = []
    for raw_app_id, raw_status, raw_latency in rows:
        app_id = str(raw_app_id) if raw_app_id is not None else None
        output.append((app_id, int(raw_status), float(raw_latency)))
    return output


def _metrics_from_samples(samples: list[tuple[int, float]]) -> dict[str, object]:
    requests = len(samples)
    server_errors = sum(1 for status, _ in samples if status >= SERVER_ERROR_STATUS)
    rate_limited = sum(1 for status, _ in samples if status == RATE_LIMITED_STATUS)
    latencies = [latency for _, latency in samples]
    avg_latency = sum(latencies) / requests if requests else None
    return _shape_metrics(
        requests=requests,
        server_errors=server_errors,
        rate_limited=rate_limited,
        avg_latency=avg_latency,
        p95_latency=_percentile_cont(latencies, P95_FRACTION),
    )


async def request_metrics(
    db: AsyncSession,
    *,
    start: datetime,
    end: datetime,
    application_id: str | None = None,
) -> dict[str, object]:
    conditions = _window_conditions(start, end, application_id)
    if _is_postgres(db):
        return await _postgres_metrics(db, conditions)
    rows = await _portable_rows(db, conditions)
    return _metrics_from_samples([(status, latency) for _, status, latency in rows])


async def request_metrics_by_application(
    db: AsyncSession, *, start: datetime, end: datetime
) -> dict[str, dict[str, object]]:
    conditions = _window_conditions(start, end, None)
    conditions.append(ApiRequestLog.application_id.is_not(None))
    if not _is_postgres(db):
        rows = await _portable_rows(db, conditions)
        grouped: dict[str, list[tuple[int, float]]] = {}
        for app_id, status, latency in rows:
            if app_id is not None:
                grouped.setdefault(app_id, []).append((status, latency))
        return {app_id: _metrics_from_samples(vals) for app_id, vals in grouped.items()}
    stmt = (
        select(
            ApiRequestLog.application_id,
            *_postgres_aggregate_columns(),
        )
        .where(*conditions)
        .group_by(ApiRequestLog.application_id)
    )
    result: dict[str, dict[str, object]] = {}
    for row in (await db.execute(stmt)).all():
        raw_app_id = getattr(row, "application_id", None)
        if raw_app_id is None:
            continue
        result[str(raw_app_id)] = _shape_row(row)
    return result
