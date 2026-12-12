from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from itertools import groupby

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.db import begin_transaction, get_db
from app.models import Scanner, ScannerTelemetry, SystemEvent, Zone
from app.api.schemas import ScannerCreate, ScannerOutages, ScannerRead, ScannerSnapshot, ScannerUpdate, ZoneShort
from app.api.utils import api_timestamp, db_timestamp, first_present, parse_event_payload
from app.timeutil import parse_iso, to_iso, utc_now

router = APIRouter(prefix="/api/scanners", tags=["Сканеры"])


def _outages(events: Iterable[SystemEvent], now: datetime, hours: int) -> ScannerOutages:
    """Считаем переходы в offline, обрезая длительности по границам периода."""
    start = now - timedelta(hours=hours)
    offline_since = last = source = None
    disconnects = total = longest = 0
    for event in events:
        at = parse_iso(event.created_at)
        if event.event_type == "scanner_offline" and offline_since is None:
            payload = parse_event_payload(event.payload)
            if first_present(payload, "previous") == "unknown":
                continue  # Первая регистрация offline не означает обрыв связи.
            if at >= start:
                disconnects += 1
            offline_since = max(at, start)
            last, source = event.created_at, first_present(payload, "source")
        elif event.event_type == "scanner_online" and offline_since is not None:
            seconds = int((at - offline_since).total_seconds())
            if at == start and disconnects == 0:
                # Простой закончился ровно на левой границе, пересечения нет.
                last = source = None
            total += seconds
            longest = max(longest, seconds)
            offline_since = None
    if offline_since is not None:
        seconds = int((now - offline_since).total_seconds())
        total += seconds
        longest = max(longest, seconds)
    return ScannerOutages(hours=hours, disconnects=disconnects, downtime_sec=total,
                          longest_sec=longest, last_disconnect_at=api_timestamp(last), last_source=source)


def _outage_report(db: Session, now: datetime, hours: int) -> dict[str, ScannerOutages]:
    """Один запрос на все платы, включая их последнее состояние перед периодом."""
    start = to_iso(now - timedelta(hours=hours))
    transitions = SystemEvent.event_type.in_(("scanner_online", "scanner_offline"))
    previous_id = (
        select(SystemEvent.id)
        .where(SystemEvent.object_id == Scanner.scanner_id, transitions, SystemEvent.created_at < start)
        .order_by(SystemEvent.created_at.desc(), SystemEvent.id.desc())
        .limit(1).correlate(Scanner).scalar_subquery()
    )
    previous = db.query(SystemEvent).select_from(Scanner).join(SystemEvent, SystemEvent.id == previous_id)
    current = db.query(SystemEvent).filter(
        SystemEvent.object_id.in_(select(Scanner.scanner_id)),
        transitions, SystemEvent.created_at.between(start, to_iso(now)),
    )
    events = (previous.union_all(current)
              .order_by(SystemEvent.object_id, SystemEvent.created_at, SystemEvent.id).yield_per(256))
    return {scanner_id: _outages(group, now, hours)
            for scanner_id, group in groupby(events, key=lambda e: e.object_id)}


def _scanner_read(scanner: Scanner, zone: Zone, snapshot: ScannerTelemetry | None = None,
                  *, now: datetime | None = None, outages: ScannerOutages | None = None) -> dict:
    alerts = [] if scanner.status == "online" else [scanner.status]
    telemetry = None
    if snapshot:
        age = ((now or utc_now()) - parse_iso(snapshot.received_at)).total_seconds()
        stale = (scanner.status != "online" or bool(snapshot.invalidated)
                 or age > settings.scanner_telemetry_stale_sec)
        telemetry = ScannerSnapshot(
            received_at=api_timestamp(snapshot.received_at), source=snapshot.source,
            firmware_version=snapshot.firmware_version, uptime_sec=snapshot.uptime_sec,
            wifi_rssi_dbm=snapshot.wifi_rssi_dbm, ble_packets=snapshot.ble_packets,
            ble_scanning=bool(snapshot.ble_scanning), stale=stale,
        )
        if stale and scanner.status == "online":
            alerts.append("telemetry_stale")
        if not stale:
            if not snapshot.ble_scanning:
                alerts.append("ble_stopped")
            if snapshot.wifi_rssi_dbm < settings.scanner_weak_wifi_dbm:
                alerts.append("weak_wifi")
    return {
        "scanner_id": scanner.scanner_id,
        "title": scanner.title,
        "zone": ZoneShort(zone_id=zone.zone_id, title=zone.title),
        "status": scanner.status,
        "last_seen_at": api_timestamp(scanner.last_seen_at),
        "telemetry": telemetry,
        "outages": outages,
        "alerts": alerts,
    }


@router.get("", response_model=list[ScannerRead], summary="Список сканеров и их состояния")
def list_scanners(
    hours: int | None = Query(default=None, ge=1, le=720, description="Период для статистики отключений"),
    db: Session = Depends(get_db),
):
    begin_transaction(db)
    now = utc_now().replace(microsecond=0)
    rows = (
        db.query(Scanner, Zone, ScannerTelemetry)
        .join(Zone, Zone.zone_id == Scanner.zone_id)
        .outerjoin(ScannerTelemetry, ScannerTelemetry.scanner_id == Scanner.scanner_id)
        .order_by(Scanner.scanner_id.asc())
        .all()
    )
    reports = _outage_report(db, now, hours) if hours else {}
    empty = _outages((), now, hours) if hours else None
    return [
        _scanner_read(scanner, zone, snapshot, now=now, outages=reports.get(scanner.scanner_id, empty))
        for scanner, zone, snapshot in rows
    ]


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
    return _scanner_read(scanner, zone, db.get(ScannerTelemetry, scanner_id))
