"""Изменение активности и состояния ключа в одной транзакции."""

import json
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Key, KeyStatus, Observation, SystemEvent
from app.timeutil import to_iso


def add_system_event(db: Session, event_type: str, object_id: str, payload: dict, now: datetime) -> None:
    db.add(SystemEvent(
        event_type=event_type, object_id=str(object_id), created_at=to_iso(now),
        payload=json.dumps(payload, ensure_ascii=False),
    ))


def reset_tracking(db: Session, key: Key, active: bool, now: datetime) -> None:
    row = db.get(KeyStatus, key.key_id)
    if row is None:
        row = KeyStatus(key_id=key.key_id, status="no_data")
        db.add(row)

    next_status = "no_data" if active else "inactive"
    if row.current_zone_id is not None:
        add_system_event(db, "zone_changed", str(key.key_id),
                         {"from": row.current_zone_id, "to": None}, now)
    if row.status != next_status:
        add_system_event(db, "status_changed", str(key.key_id),
                         {"from": row.status, "to": next_status}, now)

    key.active = int(active)
    row.status = next_status
    row.current_zone_id = None
    row.last_seen_at = None
    row.confidence = None
    row.updated_at = to_iso(now)
    if active:
        # Даже если выключение и новый пакет пришлись на одну секунду,
        # старые наблюдения не должны возвращать прежнюю комнату.
        row.observation_floor_id = db.query(func.max(Observation.id)).scalar() or 0
