
import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Тесты не должны зависеть от настоящих MQTT-паролей.
os.environ.setdefault("MQTT_USERNAME", "test_user")
os.environ.setdefault("MQTT_PASSWORD", "test_password")

from app.db import Base
from app.config import settings
from app.models import (
    Zone,
    Scanner,
    Key,
    KeyStatus,
    Observation,
    SystemEvent,
)
from app.status_worker import process_status_iteration


NOW = datetime(
    2026, 11, 28, 12, 0, 0,
    tzinfo=timezone.utc,
)


# =========================================================
# 1. Временная БД
# =========================================================

@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)

    TestSession = sessionmaker(bind=engine)
    session = TestSession()

    try:
        yield session
    finally:
        session.close()
        engine.dispose()


# =========================================================
# 2. Подготовка исходных данных
# =========================================================

@pytest.fixture
def prepared_db(db):
    created_at = "2026-11-28T10:00:00Z"

    db.add_all([
        Zone(
            zone_id="z_storage",
            title="Зона хранения",
            floor=1,
            created_at=created_at,
        ),
        Zone(
            zone_id="z_lab",
            title="Лаборатория",
            floor=1,
            created_at=created_at,
        ),
    ])
    db.commit()

    db.add(
        Scanner(
            scanner_id="scanner_test",
            title="Тестовый сканер",
            zone_id="z_storage",
            status="unknown",
            created_at=created_at,
        )
    )
    db.commit()

    db.add(
        Key(
            title="Тестовый ключ",
            beacon_id="bcn-99-1",
            active=1,
            created_at=created_at,
        )
    )
    db.commit()

    return db


def iso_time(value):
    return value.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def add_observation(
    db,
    zone_id,
    rssi,
    observed_at,
):
    db.add(
        Observation(
            beacon_id="bcn-99-1",
            scanner_id="scanner_test",
            zone_id=zone_id,
            observed_at=iso_time(observed_at),
            received_at=iso_time(observed_at),
            rssi_dbm=rssi,
            packets=3,
            battery_percent=80,
        )
    )

    db.commit()


def add_previous_status(
    db,
    zone_id="z_storage",
    status="in_zone",
    last_seen=None,
):
    db.add(
        KeyStatus(
            key_id=1,
            current_zone_id=zone_id,
            status=status,
            last_seen_at=(
                iso_time(last_seen)
                if last_seen else None
            ),
            confidence=0.9,
            updated_at=iso_time(NOW),
        )
    )

    db.commit()


# =========================================================
# 3. Создание начального статуса ключа
# =========================================================

def test_worker_creates_status_for_active_key(prepared_db):
    """Для активного ключа без статуса создаётся запись."""

    stats = process_status_iteration(
        prepared_db,
        NOW,
    )

    status = prepared_db.get(KeyStatus, 1)

    assert stats["keys_processed"] == 1
    assert status is not None
    assert status.status == "no_data"
    assert status.current_zone_id is None
    assert status.confidence is None


# =========================================================
# 4. Определение зоны и обновление key_status
# =========================================================

def test_worker_updates_key_zone(prepared_db):
    """Сильный сигнал из одной зоны определяет её как текущую."""

    observed_at = NOW - timedelta(seconds=2)

    for rssi in [-60, -61, -59]:
        add_observation(
            prepared_db,
            "z_storage",
            rssi,
            observed_at,
        )

    stats = process_status_iteration(
        prepared_db,
        NOW,
    )

    status = prepared_db.get(KeyStatus, 1)

    assert status.current_zone_id == "z_storage"
    assert status.status == "in_zone"
    assert status.confidence == 1.0

    assert status.last_seen_at == iso_time(observed_at)
    assert stats["zones_changed"] == 1
    assert stats["statuses_changed"] == 1

    # Проверяем журнал смены зоны.
    zone_event = (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="zone_changed")
        .one()
    )

    payload = json.loads(zone_event.payload)

    assert payload["from"] is None
    assert payload["to"] == "z_storage"


# =========================================================
# 5. Смена зоны при уверенном сигнале
# =========================================================

def test_worker_changes_zone_and_records_event(prepared_db):
    """При достаточном преимуществе новой зоны выполняется переход."""

    add_previous_status(
        prepared_db,
        zone_id="z_storage",
        status="in_zone",
        last_seen=NOW - timedelta(seconds=2),
    )

    observed_at = NOW - timedelta(seconds=2)

    # Старая зона: слабый сигнал.
    for rssi in [-75, -76, -74]:
        add_observation(
            prepared_db,
            "z_storage",
            rssi,
            observed_at,
        )

    # Новая зона: сильный сигнал.
    for rssi in [-50, -51, -49]:
        add_observation(
            prepared_db,
            "z_lab",
            rssi,
            observed_at,
        )

    stats = process_status_iteration(
        prepared_db,
        NOW,
    )

    status = prepared_db.get(KeyStatus, 1)

    assert status.current_zone_id == "z_lab"
    assert status.status == "in_zone"
    assert stats["zones_changed"] == 1

    zone_event = (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="zone_changed")
        .one()
    )

    payload = json.loads(zone_event.payload)

    assert payload["from"] == "z_storage"
    assert payload["to"] == "z_lab"


# =========================================================
# 6. Временная потеря ключа
# =========================================================

def test_worker_marks_key_temporarily_lost(prepared_db):
    """После таймаута 2 минуты ключ временно теряется."""

    old_time = NOW - timedelta(
        seconds=settings.status_lost_sec + 1
    )

    add_previous_status(
        prepared_db,
        zone_id="z_storage",
        status="in_zone",
        last_seen=old_time,
    )

    add_observation(
        prepared_db,
        "z_storage",
        -60,
        old_time,
    )

    stats = process_status_iteration(
        prepared_db,
        NOW,
    )

    status = prepared_db.get(KeyStatus, 1)

    assert status.current_zone_id == "z_storage"
    assert status.status == "temporarily_lost"
    assert stats["statuses_changed"] == 1

    event_record = (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="status_changed")
        .one()
    )

    payload = json.loads(event_record.payload)

    assert payload["from"] == "in_zone"
    assert payload["to"] == "temporarily_lost"


# =========================================================
# 7. Отсутствие подтверждения более 10 минут
# =========================================================

def test_worker_marks_key_unconfirmed(prepared_db):
    """После длительного отсутствия сигнал становится unconfirmed."""

    old_time = NOW - timedelta(
        seconds=settings.status_unconfirmed_sec + 1
    )

    add_previous_status(
        prepared_db,
        zone_id="z_storage",
        status="temporarily_lost",
        last_seen=old_time,
    )

    add_observation(
        prepared_db,
        "z_storage",
        -60,
        old_time,
    )

    process_status_iteration(
        prepared_db,
        NOW,
    )

    status = prepared_db.get(KeyStatus, 1)

    assert status.current_zone_id == "z_storage"
    assert status.status == "unconfirmed"


# =========================================================
# 8. Проверка отключения сканера
# =========================================================

def test_worker_marks_stale_scanner_offline(prepared_db):
    """Сканер без сообщений дольше порога переводится в offline."""

    scanner = prepared_db.get(
        Scanner,
        "scanner_test",
    )

    scanner.status = "online"
    scanner.last_seen_at = iso_time(
        NOW - timedelta(
            seconds=settings.scanner_offline_sec + 1
        )
    )

    prepared_db.commit()

    stats = process_status_iteration(
        prepared_db,
        NOW,
    )

    assert scanner.status == "offline"
    assert stats["scanners_offline"] == 1

    event_record = (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="scanner_offline")
        .one()
    )

    payload = json.loads(event_record.payload)

    assert payload["source"] == "timeout"


# =========================================================
# 9. Неактивные ключи не пересчитываются
# =========================================================

def test_worker_skips_inactive_keys(prepared_db):
    """Отключённый ключ не должен получать новый статус."""

    key = (
        prepared_db.query(Key)
        .filter_by(beacon_id="bcn-99-1")
        .one()
    )

    key.active = 0
    prepared_db.commit()

    stats = process_status_iteration(
        prepared_db,
        NOW,
    )

    assert stats["keys_processed"] == 0
    assert prepared_db.get(KeyStatus, key.key_id) is None
