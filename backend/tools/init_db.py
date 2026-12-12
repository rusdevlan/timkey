"""Создание или обновление базы ТимКлюч без перезаписи справочников."""

import argparse
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import engine, SessionLocal, begin_transaction
from app.models import Key, Scanner, Zone
from app.schema import initialize_schema
from tools.seed import seed_pilot, ZONES, SCANNERS


def init_db(*, schema_only: bool = False) -> None:
    initialize_schema(engine)
    print("Схема базы данных актуальна.")
    if schema_only:
        return

    with SessionLocal.begin() as db:
        begin_transaction(db, write=True)
        # Ранее инициализатор мог прерваться после сохранения зон или сканеров.
        # Не возвращаем маячки, которые пользователь уже переназначил.
        zones = {row.zone_id for row in db.query(Zone.zone_id)}
        scanners = {row.scanner_id for row in db.query(Scanner.scanner_id)}
        if db.query(Key.key_id).first() or zones - ZONES.keys() or scanners - SCANNERS.keys():
            return
        seed_pilot(db)
    print("Справочники пилота заполнены.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema-only", action="store_true", help="Не добавлять данные пилота")
    init_db(schema_only=parser.parse_args().schema_only)
