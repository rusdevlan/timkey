from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from fastapi import HTTPException

from app.timeutil import parse_iso, to_iso, utc_now


def db_timestamp(value: datetime | None = None) -> str:
    return to_iso(value or utc_now())


def api_timestamp(value: str | datetime | None) -> str | None:
    """Return a UTC ISO-8601 timestamp ending in Z for API responses."""
    if value is None:
        return None
    try:
        # Сохраняем дробные границы запрошенного периода для статистики.
        return parse_iso(value).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError):
        # Do not hide legacy values that cannot be parsed; caller still gets
        # the original string, while new writes always use canonical UTC.
        return str(value)


def parse_query_datetime(value: str | None, field_name: str) -> datetime | None:
    if value is None:
        return None
    try:
        return parse_iso(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Параметр '{field_name}' должен быть датой ISO 8601",
        ) from exc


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
