from datetime import UTC, datetime, timedelta

from app.core.errors import AppError
from app.shared.time import utc_now

DEFAULT_PERIOD_HOURS = 24


def normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def resolve_period(
    from_value: datetime | None, to_value: datetime | None
) -> tuple[datetime, datetime]:
    end = normalize_utc(to_value) if to_value is not None else utc_now()
    start = (
        normalize_utc(from_value)
        if from_value is not None
        else end - timedelta(hours=DEFAULT_PERIOD_HOURS)
    )
    if start >= end:
        raise AppError("VALIDATION_ERROR", message="'from' must be before 'to'")
    return start, end


def period_payload(start: datetime, end: datetime) -> dict[str, str]:
    return {"from": start.isoformat(), "to": end.isoformat()}
