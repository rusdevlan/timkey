"""Полные выборки для аналитики и воспроизведения наблюдений."""

import csv
from datetime import datetime
from io import StringIO
from typing import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Key, Observation
from app.timeutil import to_iso

CSV_COLUMNS = ("observed_at", "scanner_id", "zone_id", "beacon_id", "rssi_dbm", "packets")


def period_filters(column, start: datetime, end: datetime, *, include_end: bool = False):
    """В БД целые секунды. В запросе обе границы могут быть дробными."""
    left = column > to_iso(start) if start.microsecond else column >= to_iso(start)
    right = column <= to_iso(end) if include_end or end.microsecond else column < to_iso(end)
    return left, right


def observation_filters(start: datetime, end: datetime, key_id: int | None):
    # Даже для общего отчёта выбираем диапазоны по ix_obs_beacon_time.
    # Фильтр только по времени вынудил бы SQLite читать весь архив.
    beacons = select(Key.beacon_id)
    if key_id is not None:
        beacons = beacons.where(Key.key_id == key_id)
    return (Observation.beacon_id.in_(beacons), *period_filters(Observation.observed_at, start, end))


def observation_csv(db: Session, start: datetime, end: datetime,
                    key_id: int | None = None) -> Iterator[str]:
    """Выгрузка без прореживания графика, с ограниченным расходом памяти."""
    query = (select(*(getattr(Observation, name) for name in CSV_COLUMNS))
             .where(*observation_filters(start, end, key_id))
             .order_by(Observation.observed_at, Observation.id)
             .execution_options(yield_per=512))
    buffer = StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for rows in db.execute(query).partitions(512):
        writer.writerows(rows)
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()
    if buffer.tell():
        yield buffer.getvalue()
