"""Добавляет недостающие записи пилота, сохраняя пользовательские настройки."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy.orm import Session

from app.db import SessionLocal, engine, begin_transaction
from app.models import Key, Scanner, Zone
from app.schema import repair_key_statuses, require_current_schema
from app.timeutil import to_iso, utc_now

ZONES = {
    "z_storage": "Зона хранения ключей (вахта)",
    "z_corridor": "Коридор",
    "z_lab": "Лаборатория",
}
SCANNERS = {
    "scanner_01": ("Сканер 1 (вахта)", "z_storage"),
    "scanner_02": ("Сканер 2 (коридор)", "z_corridor"),
    "scanner_03": ("Сканер 3 (лаборатория)", "z_lab"),
}


def seed_pilot(db: Session) -> None:
    now = to_iso(utc_now())
    for zone_id, title in ZONES.items():
        if db.get(Zone, zone_id) is None:
            db.add(Zone(zone_id=zone_id, title=title, floor=1, created_at=now))
    db.flush()

    for scanner_id, (title, zone_id) in SCANNERS.items():
        if db.get(Scanner, scanner_id) is None:
            db.add(Scanner(scanner_id=scanner_id, title=title, zone_id=zone_id, created_at=now))
    db.flush()

    for number in range(1, 4):
        beacon_id = f"bcn-1-{number}"
        if not db.query(Key.key_id).filter_by(beacon_id=beacon_id).first():
            db.add(Key(title=f"Ключи {number}", beacon_id=beacon_id, created_at=now))
    db.flush()
    repair_key_statuses(db)


if __name__ == "__main__":
    require_current_schema(engine)
    with SessionLocal.begin() as session:
        begin_transaction(session, write=True)
        seed_pilot(session)
    print("Справочники пилота заполнены.")
