from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Key, KeyStatus, Scanner, Zone
from app.api.schemas import ZoneCreate, ZoneRead, ZoneUpdate
from app.api.utils import db_timestamp, api_timestamp

router = APIRouter(prefix="/api/zones", tags=["Зоны"])


def _zone_counts(db: Session) -> tuple[dict[str, int], dict[str, int]]:
    scanner_rows = (
        db.query(Scanner.zone_id, func.count(Scanner.scanner_id))
        .group_by(Scanner.zone_id).all()
    )
    key_rows = (
        db.query(KeyStatus.current_zone_id, func.count(KeyStatus.key_id))
        .join(Key, Key.key_id == KeyStatus.key_id)
        .filter(Key.active == 1, KeyStatus.current_zone_id.is_not(None))
        .group_by(KeyStatus.current_zone_id).all()
    )
    return dict(scanner_rows), dict(key_rows)


def _zone_read(zone: Zone, scanner_counts: dict[str, int], key_counts: dict[str, int]) -> dict:
    return {
        "zone_id": zone.zone_id,
        "title": zone.title,
        "floor": zone.floor,
        "description": zone.description,
        "created_at": api_timestamp(zone.created_at),
        "scanners_count": scanner_counts.get(zone.zone_id, 0),
        "keys_count": key_counts.get(zone.zone_id, 0),
    }


@router.get("", response_model=list[ZoneRead], summary="Список зон и количества устройств/ключей")
def list_zones(db: Session = Depends(get_db)):
    zones = db.query(Zone).order_by(Zone.zone_id.asc()).all()
    scanner_counts, key_counts = _zone_counts(db)
    return [_zone_read(zone, scanner_counts, key_counts) for zone in zones]


@router.post("", response_model=ZoneRead, status_code=201, summary="Создать зону")
def create_zone(data: ZoneCreate, db: Session = Depends(get_db)):
    if db.get(Zone, data.zone_id):
        raise HTTPException(status_code=409, detail="Зона с таким zone_id уже существует")
    zone = Zone(
        zone_id=data.zone_id,
        title=data.title.strip(),
        floor=data.floor,
        description=data.description,
        created_at=db_timestamp(),
    )
    try:
        db.add(zone)
        db.commit()
        db.refresh(zone)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Зона с таким zone_id уже существует") from exc
    return _zone_read(zone, {}, {})


@router.put("/{zone_id}", response_model=ZoneRead, summary="Изменить зону")
def update_zone(zone_id: str, data: ZoneUpdate, db: Session = Depends(get_db)):
    zone = db.get(Zone, zone_id)
    if zone is None:
        raise HTTPException(status_code=404, detail="Зона не найдена")
    changes = data.model_dump(exclude_unset=True)
    for field_name, value in changes.items():
        setattr(zone, field_name, value.strip() if field_name == "title" else value)
    db.commit()
    db.refresh(zone)
    scanner_counts, key_counts = _zone_counts(db)
    return _zone_read(zone, scanner_counts, key_counts)
