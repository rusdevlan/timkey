from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Scanner, Zone
from app.api.schemas import ScannerCreate, ScannerRead, ScannerUpdate, ZoneShort
from app.api.utils import api_timestamp, db_timestamp

router = APIRouter(prefix="/api/scanners", tags=["Сканеры"])


def _scanner_read(scanner: Scanner, zone: Zone) -> dict:
    return {
        "scanner_id": scanner.scanner_id,
        "title": scanner.title,
        "zone": ZoneShort(zone_id=zone.zone_id, title=zone.title),
        "status": scanner.status,
        "last_seen_at": api_timestamp(scanner.last_seen_at),
    }


@router.get("", response_model=list[ScannerRead], summary="Список сканеров и их состояния")
def list_scanners(db: Session = Depends(get_db)):
    rows = (
        db.query(Scanner, Zone)
        .join(Zone, Zone.zone_id == Scanner.zone_id)
        .order_by(Scanner.scanner_id.asc())
        .all()
    )
    return [_scanner_read(scanner, zone) for scanner, zone in rows]


@router.post("", response_model=ScannerRead, status_code=201, summary="Зарегистрировать сканер")
def create_scanner(data: ScannerCreate, db: Session = Depends(get_db)):
    if db.get(Scanner, data.scanner_id):
        raise HTTPException(status_code=409, detail="Сканер с таким scanner_id уже существует")
    zone = db.get(Zone, data.zone_id)
    if zone is None:
        raise HTTPException(status_code=404, detail="Указанная зона не найдена")
    scanner = Scanner(
        scanner_id=data.scanner_id,
        title=data.title.strip(),
        zone_id=data.zone_id,
        status="unknown",
        last_seen_at=None,
        created_at=db_timestamp(),
    )
    try:
        db.add(scanner)
        db.commit()
        db.refresh(scanner)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Сканер с таким scanner_id уже существует") from exc
    return _scanner_read(scanner, zone)


@router.put("/{scanner_id}", response_model=ScannerRead, summary="Изменить сканер")
def update_scanner(scanner_id: str, data: ScannerUpdate, db: Session = Depends(get_db)):
    scanner = db.get(Scanner, scanner_id)
    if scanner is None:
        raise HTTPException(status_code=404, detail="Сканер не найден")
    changes = data.model_dump(exclude_unset=True)
    if "zone_id" in changes:
        zone = db.get(Zone, changes["zone_id"])
        if zone is None:
            raise HTTPException(status_code=404, detail="Указанная зона не найдена")
        scanner.zone_id = changes["zone_id"]
    else:
        zone = db.get(Zone, scanner.zone_id)
    if "title" in changes:
        scanner.title = changes["title"].strip()
    db.commit()
    db.refresh(scanner)
    return _scanner_read(scanner, zone)
