from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from math import sqrt

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db import begin_transaction, get_db
from app.models import Key, KeyStatus, Observation, Scanner, Zone
from app.observations import observation_csv, observation_filters
from app.api.keys import key_transitions
from app.api.schemas import AnalyticsReport, KeyAnalytics, MissingKey, MissingReport, SignalSummary, ZoneShort
from app.api.utils import api_timestamp, parse_query_datetime
from app.timeutil import parse_iso, utc_now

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
                age_minutes = max(0, int((now - parse_iso(last_seen)).total_seconds() // 60))
            except (TypeError, ValueError, OverflowError):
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


def report_period(
    from_: str = Query(alias="from", description="Начало включительно, ISO 8601"),
    to: str = Query(description="Конец не включается, ISO 8601"),
) -> tuple[datetime, datetime]:
    start = parse_query_datetime(from_, "from")
    end = parse_query_datetime(to, "to")
    if not start or not end or start >= end:
        raise HTTPException(422, "Начало периода должно быть раньше конца")
    return start, end


def signal_summaries(db: Session, start: datetime, end: datetime, key_id: int | None):
    # RSSI разных приёмников нельзя смешивать в одну оценку разброса.
    rssi = Observation.rssi_dbm
    records = (
        db.query(
            Observation.beacon_id, Scanner.scanner_id, Scanner.title,
            func.count().label("samples"), func.sum(Observation.packets).label("packets"),
            func.min(rssi).label("weakest"), func.max(rssi).label("strongest"),
            func.avg(rssi).label("mean"), func.avg(rssi * rssi).label("mean_square"),
        )
        .join(Scanner, Observation.scanner_id == Scanner.scanner_id)
        .filter(*observation_filters(start, end, key_id))
        .group_by(Observation.beacon_id, Scanner.scanner_id, Scanner.title)
        .order_by(Observation.beacon_id, Scanner.scanner_id)
    )
    result = defaultdict(list)
    for row in records:
        deviation = sqrt(max(0, row.mean_square - row.mean ** 2))
        result[row.beacon_id].append(SignalSummary(
            scanner_id=row.scanner_id, scanner_title=row.title, observations=row.samples,
            packets=row.packets, min_dbm=row.weakest, max_dbm=row.strongest,
            mean_dbm=round(row.mean, 2), stddev_dbm=round(deviation, 2) if row.samples > 1 else None,
        ))
    return result


@router.get("/analytics", response_model=AnalyticsReport, summary="История и статистика сигнала за период")
def analytics(
    period: tuple[datetime, datetime] = Depends(report_period),
    key_id: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
):
    begin_transaction(db)
    start, end = period
    query = db.query(Key).order_by(Key.key_id)
    if key_id is not None:
        query = query.filter(Key.key_id == key_id)
    keys = query.all()
    if key_id is not None and not keys:
        raise HTTPException(404, "Ключ не найден")
    signals = signal_summaries(db, start, end, key_id)
    return AnalyticsReport(
        **{"from": api_timestamp(start), "to": api_timestamp(end)},
        keys=[KeyAnalytics(
            **key_transitions(db, key, start, end),
            title=key.title, beacon_id=key.beacon_id, signals=signals[key.beacon_id],
        ) for key in keys],
    )


@router.get("/observations.csv", response_class=StreamingResponse, summary="Полный CSV наблюдений для replay")
def export_observations(
    period: tuple[datetime, datetime] = Depends(report_period),
    key_id: int | None = Query(default=None, ge=1),
    db: Session = Depends(get_db),
):
    if key_id is not None and db.get(Key, key_id) is None:
        raise HTTPException(404, "Ключ не найден")
    start, end = period
    bind = db.get_bind()

    def chunks():
        # У потока собственная сессия на всё время скачивания.
        with Session(bind) as reader:
            yield "\ufeff"
            yield from observation_csv(reader, start, end, key_id)

    suffix = f"_key{key_id}" if key_id else ""
    name = f"observations_{start:%Y%m%d_%H%M%S}_{end:%Y%m%d_%H%M%S}{suffix}.csv"
    return StreamingResponse(chunks(), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})
