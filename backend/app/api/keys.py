from __future__ import annotations

from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Key, KeyStatus, Observation, SystemEvent, Zone
from app.api.schemas import (
    KeyCreate, KeyHistory, KeyRead, KeyUpdate, ObservationRead,
    StatusChange, ZoneChange, ZoneShort,
)
from app.api.utils import (
    api_timestamp, db_timestamp, first_present, parse_event_payload,
    parse_query_datetime, utc_now,
)

router = APIRouter(prefix="/api/keys", tags=["Ключи"])
MAX_HISTORY_OBSERVATIONS = 5000


def _key_rows(db: Session, key_id: int | None = None):
    query = (
        db.query(Key, KeyStatus, Zone)
        .outerjoin(KeyStatus, KeyStatus.key_id == Key.key_id)
        .outerjoin(Zone, Zone.zone_id == KeyStatus.current_zone_id)
    )
    if key_id is not None:
        query = query.filter(Key.key_id == key_id)
    return query


def _key_read(db: Session, key: Key, status: KeyStatus | None, zone: Zone | None) -> dict:
    latest_battery = (
        db.query(Observation.battery_percent)
        .filter(
            Observation.beacon_id == key.beacon_id,
            Observation.battery_percent.is_not(None),
        )
        .order_by(Observation.observed_at.desc(), Observation.id.desc())
        .first()
    )
    return {
        "key_id": key.key_id,
        "title": key.title,
        "beacon_id": key.beacon_id,
        "active": bool(key.active),
        "note": key.note,
        "status": status.status if status else "no_data",
        "zone": ZoneShort(zone_id=zone.zone_id, title=zone.title) if zone else None,
        "last_seen_at": api_timestamp(status.last_seen_at) if status else None,
        "confidence": status.confidence if status else None,
        "battery_percent": latest_battery[0] if latest_battery else None,
        "updated_at": api_timestamp(status.updated_at) if status else None,
    }


@router.get("", response_model=list[KeyRead], summary="Список ключей и их текущие статусы")
def list_keys(
    status: Literal["in_zone", "low_confidence", "temporarily_lost", "unconfirmed", "no_data"] | None = Query(default=None, description="Фильтр по статусу"),
    zone_id: str | None = Query(default=None, description="Фильтр по текущей зоне"),
    db: Session = Depends(get_db),
):
    query = _key_rows(db)
    if status is not None:
        query = query.filter(KeyStatus.status == status)
    if zone_id is not None:
        query = query.filter(KeyStatus.current_zone_id == zone_id)
    rows = query.order_by(Key.key_id.asc()).all()
    return [_key_read(db, key, key_status, zone) for key, key_status, zone in rows]


@router.get("/{key_id}", response_model=KeyRead, summary="Карточка одного ключа")
def get_key(key_id: int, db: Session = Depends(get_db)):
    row = _key_rows(db, key_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Ключ не найден")
    return _key_read(db, *row)


@router.post("", response_model=KeyRead, status_code=201, summary="Создать ключ")
def create_key(data: KeyCreate, db: Session = Depends(get_db)):
    if db.query(Key).filter(Key.beacon_id == data.beacon_id).first():
        raise HTTPException(status_code=409, detail="Ключ с таким beacon_id уже зарегистрирован")

    key = Key(
        title=data.title.strip(),
        beacon_id=data.beacon_id,
        active=1,
        note=data.note,
        created_at=db_timestamp(),
    )
    try:
        db.add(key)
        db.flush()
        db.add(KeyStatus(
            key_id=key.key_id,
            current_zone_id=None,
            status="no_data",
            last_seen_at=None,
            confidence=0.0,
            updated_at=db_timestamp(),
        ))
        db.commit()
        db.refresh(key)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Ключ с таким beacon_id уже зарегистрирован") from exc

    return _key_read(db, key, db.get(KeyStatus, key.key_id), None)


@router.put("/{key_id}", response_model=KeyRead, summary="Изменить карточку ключа")
def update_key(key_id: int, data: KeyUpdate, db: Session = Depends(get_db)):
    key = db.get(Key, key_id)
    if key is None:
        raise HTTPException(status_code=404, detail="Ключ не найден")

    changes = data.model_dump(exclude_unset=True)
    if "title" in changes:
        key.title = changes["title"].strip()
    if "beacon_id" in changes:
        duplicate = db.query(Key).filter(
            Key.beacon_id == changes["beacon_id"], Key.key_id != key_id
        ).first()
        if duplicate:
            raise HTTPException(status_code=409, detail="Ключ с таким beacon_id уже зарегистрирован")
        key.beacon_id = changes["beacon_id"]
    if "active" in changes:
        key.active = 1 if changes["active"] else 0
    if "note" in changes:
        key.note = changes["note"]

    try:
        db.commit()
        db.refresh(key)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Не удалось сохранить ключ: конфликт уникальности") from exc

    row = _key_rows(db, key_id).first()
    return _key_read(db, *row)


@router.get("/{key_id}/history", response_model=KeyHistory, summary="История наблюдений и смен зон/статусов")
def get_key_history(
    key_id: int,
    from_: str | None = Query(default=None, alias="from", description="Начало периода, ISO 8601 UTC"),
    to: str | None = Query(default=None, description="Конец периода, ISO 8601 UTC"),
    db: Session = Depends(get_db),
):
    key = db.get(Key, key_id)
    if key is None:
        raise HTTPException(status_code=404, detail="Ключ не найден")

    now = utc_now()
    start_dt = parse_query_datetime(from_, "from") if from_ else now - timedelta(hours=1)
    end_dt = parse_query_datetime(to, "to") if to else now
    if start_dt is None or end_dt is None or start_dt >= end_dt:
        raise HTTPException(status_code=422, detail="Параметр 'from' должен быть раньше 'to'")

    start_db = db_timestamp(start_dt)
    end_db = db_timestamp(end_dt)
    observations_all = (
        db.query(Observation)
        .filter(
            Observation.beacon_id == key.beacon_id,
            Observation.observed_at >= start_db,
            Observation.observed_at <= end_db,
        )
        .order_by(Observation.observed_at.asc(), Observation.id.asc())
        .all()
    )

    truncated = len(observations_all) > MAX_HISTORY_OBSERVATIONS
    if truncated:
        count = len(observations_all)
        indexes = [round(i * (count - 1) / (MAX_HISTORY_OBSERVATIONS - 1))
                   for i in range(MAX_HISTORY_OBSERVATIONS)]
        observations = [observations_all[index] for index in indexes]
    else:
        observations = observations_all

    observation_items = [ObservationRead(
        observed_at=api_timestamp(item.observed_at),
        scanner_id=item.scanner_id,
        zone_id=item.zone_id,
        rssi_dbm=item.rssi_dbm,
        packets=item.packets,
    ) for item in observations]

    events = (
        db.query(SystemEvent)
        .filter(
            SystemEvent.event_type.in_(["zone_changed", "status_changed"]),
            SystemEvent.object_id.in_([str(key_id), key.beacon_id]),
            SystemEvent.created_at >= start_db,
            SystemEvent.created_at <= end_db,
        )
        .order_by(SystemEvent.created_at.asc(), SystemEvent.id.asc())
        .all()
    )
    zone_changes = []
    status_changes = []
    for event in events:
        payload = parse_event_payload(event.payload)
        if event.event_type == "zone_changed":
            zone_changes.append(ZoneChange(
                at=api_timestamp(event.created_at),
                from_zone_id=first_present(payload, "from_zone_id", "old_zone_id", "from", "old"),
                to_zone_id=first_present(payload, "to_zone_id", "new_zone_id", "to", "new"),
            ))
        elif event.event_type == "status_changed":
            status_changes.append(StatusChange(
                at=api_timestamp(event.created_at),
                **{
                    "from": first_present(payload, "from", "old_status", "previous", "old_value"),
                    "to": first_present(payload, "to", "new_status", "current", "new_value"),
                },
            ))

    return KeyHistory(
        key_id=key_id,
        **{"from": api_timestamp(start_dt), "to": api_timestamp(end_dt)},
        zone_changes=zone_changes,
        status_changes=status_changes,
        observations=observation_items,
        observations_truncated=truncated,
    )
