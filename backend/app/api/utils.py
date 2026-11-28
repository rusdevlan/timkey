from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    """Make a datetime timezone-aware and normalize it to UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def db_timestamp(value: datetime | None = None) -> str:
    """Canonical DB timestamp. Existing backend timestamps use ISO +00:00."""
    return as_utc(value or utc_now()).isoformat(timespec="microseconds")


def api_timestamp(value: str | datetime | None) -> str | None:
    """Return a UTC ISO-8601 timestamp ending in Z for API responses."""
    if value is None:
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )
        parsed = as_utc(parsed)
        return parsed.isoformat(timespec="seconds").replace("+00:00", "Z")
    except (TypeError, ValueError):
        # Do not hide legacy values that cannot be parsed; caller still gets
        # the original string, while new writes always use canonical UTC.
        return str(value)


def parse_query_datetime(value: str | None, field_name: str) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Параметр '{field_name}' должен быть датой ISO 8601",
        ) from exc
    return as_utc(parsed)


def parse_event_payload(value: str | None) -> Any:
    if value is None or value == "":
        return None
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {"raw": str(value)}


def first_present(data: Any, *names: str) -> Any:
    if not isinstance(data, dict):
        return None
    for name in names:
        if name in data:
            return data[name]
    return None
