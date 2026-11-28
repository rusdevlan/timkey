from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Key, KeyStatus, Zone
from app.api.schemas import MissingKey, MissingReport, ZoneShort
from app.api.utils import api_timestamp, as_utc, utc_now

router = APIRouter(prefix="/api/reports", tags=["Отчёты"])


@router.get("/missing", response_model=MissingReport, summary="Отчёт о ключах вне покрытия")
def missing_keys(
    minutes: int = Query(default=10, ge=1, description="Порог отсутствия в минутах"),
    db: Session = Depends(get_db),
):
    now = utc_now()
    rows = (
        db.query(Key, KeyStatus, Zone)
        .outerjoin(KeyStatus, KeyStatus.key_id == Key.key_id)
        .outerjoin(Zone, Zone.zone_id == KeyStatus.current_zone_id)
        .filter(Key.active == 1)
        .order_by(Key.key_id.asc())
        .all()
    )

    result: list[MissingKey] = []
    for key, key_status, zone in rows:
        status = key_status.status if key_status else "no_data"
        last_seen = key_status.last_seen_at if key_status else None
        if last_seen:
            try:
                from datetime import datetime
                parsed_last_seen = datetime.fromisoformat(str(last_seen).replace("Z", "+00:00"))
                age_minutes = max(0, int((now - as_utc(parsed_last_seen)).total_seconds() // 60))
            except ValueError:
                # A malformed legacy timestamp must not crash the report.
                age_minutes = minutes if status in {"temporarily_lost", "unconfirmed"} else 0
        else:
            age_minutes = None

        should_include = (
            status in {"temporarily_lost", "unconfirmed", "no_data"}
            or (age_minutes is not None and age_minutes >= minutes)
        )
        if not should_include:
            continue

        result.append(MissingKey(
            key_id=key.key_id,
            title=key.title,
            status=status,
            last_zone=ZoneShort(zone_id=zone.zone_id, title=zone.title) if zone else None,
            last_seen_at=api_timestamp(last_seen),
            minutes_missing=age_minutes,
        ))

    return MissingReport(
        minutes=minutes,
        generated_at=api_timestamp(now),
        keys=result,
    )
