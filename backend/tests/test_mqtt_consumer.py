
import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Для тестов брокер не нужен. Эти значения нужны только
# для загрузки настроек приложения при импорте модулей.
os.environ.setdefault("MQTT_USERNAME", "test_user")
os.environ.setdefault("MQTT_PASSWORD", "test_password")

from app.db import Base
from app.config import settings
from app.models import Zone, Scanner, ScannerTelemetry, Key, Observation, SystemEvent
from app.mqtt_consumer import process_observation, process_scanner_status, process_telemetry
from app.status_worker import update_scanner_statuses
from app.timeutil import parse_iso


# =========================================================
# 1. Подготовка временной базы данных
# =========================================================

@pytest.fixture
def db():
    """Создаёт отдельную SQLite-базу в памяти для каждого теста."""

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

    TestSession = sessionmaker(
        bind=engine,
        autocommit=False,
        autoflush=False,
    )

    session = TestSession()

    try:
        yield session
    finally:
        session.close()
        engine.dispose()


# =========================================================
# 2. Начальные тестовые данные
# =========================================================

@pytest.fixture
def prepared_db(db):
    """Добавляет тестовую зону, сканер и маячок."""

    created_at = "2026-11-28T10:00:00Z"

    # Сначала создаём зону
    db.add(
        Zone(
            zone_id="z_test",
            title="Тестовая зона",
            floor=1,
            created_at=created_at,
        )
    )
    db.commit()

    # Затем сканер, привязанный к зоне
    db.add(
        Scanner(
            scanner_id="scanner_test",
            title="Тестовый сканер",
            zone_id="z_test",
            status="unknown",
            created_at=created_at,
        )
    )
    db.commit()

    # Затем маячок
    db.add(
        Key(
            title="Тестовая связка ключей",
            beacon_id="bcn-99-1",
            active=1,
            created_at=created_at,
        )
    )
    db.commit()

    return db


# =========================================================
# 3. Вспомогательные функции тестирования
# =========================================================

def observation_topic(scanner_id="scanner_test"):
    """Формирует топик наблюдений."""

    return (
        f"{settings.mqtt_topic_prefix}/"
        f"scanners/{scanner_id}/observations"
    )


def status_topic(scanner_id="scanner_test"):
    """Формирует топик статуса сканера."""

    return (
        f"{settings.mqtt_topic_prefix}/"
        f"scanners/{scanner_id}/status"
    )


def make_payload(
    scanner_id="scanner_test",
    beacon_id="bcn-99-1",
    rssi_dbm=-61,
    packets=3,
    battery_percent=82,
    **extra,
):
    """Формирует JSON-сообщение наблюдения."""

    data = {
        "scanner_id": scanner_id,
        "beacon_id": beacon_id,
        "rssi_dbm": rssi_dbm,
        "packets": packets,
        "battery_percent": battery_percent,
    }

    data.update(extra)

    return json.dumps(data).encode("utf-8")


# =========================================================
# 4. Тесты обработки наблюдений
# =========================================================

def test_valid_observation_is_saved(prepared_db):
    """Корректное наблюдение должно сохраниться в БД."""

    result = process_observation(
        prepared_db,
        observation_topic(),
        make_payload(),
    )

    observation = prepared_db.query(Observation).one()
    scanner = prepared_db.get(Scanner, "scanner_test")

    assert result is True
    assert observation.beacon_id == "bcn-99-1"
    assert observation.scanner_id == "scanner_test"
    assert observation.zone_id == "z_test"
    assert observation.rssi_dbm == -61
    assert observation.packets == 3
    assert observation.battery_percent == 82

    assert observation.received_at is not None
    assert observation.observed_at is not None

    assert scanner.status == "online"
    assert scanner.last_seen_at is not None


def test_zone_is_taken_from_database(prepared_db):
    """Сервер должен игнорировать zone_id из MQTT-сообщения."""

    payload = make_payload(zone_id="wrong_zone")

    result = process_observation(
        prepared_db,
        observation_topic(),
        payload,
    )

    observation = prepared_db.query(Observation).one()

    assert result is True
    assert observation.zone_id == "z_test"
    assert observation.zone_id != "wrong_zone"


def test_invalid_json_is_not_saved(prepared_db):
    """Битый JSON должен фиксироваться как invalid_message."""

    result = process_observation(
        prepared_db,
        observation_topic(),
        b"{broken",
    )

    observations_count = prepared_db.query(Observation).count()

    event_record = (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="invalid_message")
        .one()
    )

    assert result is False
    assert observations_count == 0
    assert event_record.event_type == "invalid_message"


def test_invalid_rssi_is_not_saved(prepared_db):
    """RSSI за допустимыми границами должен отклоняться."""

    payload = make_payload(rssi_dbm=-200)

    result = process_observation(
        prepared_db,
        observation_topic(),
        payload,
    )

    assert result is False
    assert prepared_db.query(Observation).count() == 0
    assert (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="invalid_message")
        .count()
        == 1
    )


def test_scanner_id_mismatch_is_rejected(prepared_db):
    """ID сканера в топике должен совпадать с ID в сообщении."""

    result = process_observation(
        prepared_db,
        observation_topic("another_scanner"),
        make_payload(scanner_id="scanner_test"),
    )

    assert result is False
    assert prepared_db.query(Observation).count() == 0

    assert (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="invalid_message")
        .count()
        == 1
    )


def test_unknown_scanner_is_rejected(prepared_db):
    """Незарегистрированный сканер не должен создавать наблюдение."""

    result = process_observation(
        prepared_db,
        observation_topic("unknown_scanner"),
        make_payload(scanner_id="unknown_scanner"),
    )

    assert result is False
    assert prepared_db.query(Observation).count() == 0

    event_record = (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="invalid_message")
        .one()
    )

    assert event_record.object_id == "unknown_scanner"


def test_unknown_beacon_is_not_saved(prepared_db):
    """Неизвестный маячок должен фиксироваться как unknown_beacon."""

    result = process_observation(
        prepared_db,
        observation_topic(),
        make_payload(beacon_id="bcn-unknown"),
    )

    assert result is False
    assert prepared_db.query(Observation).count() == 0

    event_record = (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="unknown_beacon")
        .one()
    )

    assert event_record.object_id == "bcn-unknown"


def test_unknown_beacon_rate_limit_is_per_beacon_across_scanners(prepared_db, monkeypatch):
    start = datetime(2026, 11, 28, 10, tzinfo=timezone.utc)
    monkeypatch.setattr("app.mqtt_consumer.utc_now", lambda: now)
    prepared_db.add(Scanner(scanner_id="other", title="Второй", zone_id="z_test",
                            created_at="2026-11-28T10:00:00Z"))
    prepared_db.commit()
    for offset, scanner, beacon in [(0, "scanner_test", "bcn-1-2"), (59, "other", "bcn-1-2"),
                                    (59, "other", "bcn-1-3"), (60, "other", "bcn-1-2")]:
        now = start + timedelta(seconds=offset)
        assert not process_observation(prepared_db, observation_topic(scanner), make_payload(scanner, beacon))
    events = prepared_db.query(SystemEvent).order_by(SystemEvent.id).all()
    assert [(e.object_id, e.created_at) for e in events] == [
        ("bcn-1-2", "2026-11-28T10:00:00Z"), ("bcn-1-3", "2026-11-28T10:00:59Z"),
        ("bcn-1-2", "2026-11-28T10:01:00Z"),
    ]


def test_inactive_beacon_is_not_saved(prepared_db):
    """Неактивный маячок не должен попадать в observations."""

    beacon = (
        prepared_db.query(Key)
        .filter_by(beacon_id="bcn-99-1")
        .one()
    )

    beacon.active = 0
    prepared_db.commit()

    result = process_observation(
        prepared_db,
        observation_topic(),
        make_payload(),
    )

    assert result is False
    assert prepared_db.query(Observation).count() == 0

    assert (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="unknown_beacon")
        .count()
        == 1
    )


# =========================================================
# 5. Тесты обработки статусов сканеров
# =========================================================

def telemetry_payload(**changes):
    data = dict(scanner_id="scanner_test", firmware_version="1.1.0", uptime_sec=400,
                wifi_rssi_dbm=-60, ble_packets=124, ble_scanning=True)
    return json.dumps({**data, **changes}).encode()


def test_telemetry_updates_one_snapshot_and_survives_reboot(prepared_db):
    db = prepared_db
    topic = status_topic().removesuffix("status") + "telemetry"
    assert process_telemetry(db, topic, telemetry_payload())
    scanner = db.get(Scanner, "scanner_test")
    snapshot = db.query(ScannerTelemetry).one()
    assert scanner.status == "online" and scanner.last_seen_at == snapshot.received_at
    assert snapshot.source == "esp32" and snapshot.ble_packets == 124
    assert process_telemetry(db, topic, telemetry_payload(uptime_sec=1, ble_packets=0))
    assert db.query(ScannerTelemetry).one().ble_packets == 0
    assert snapshot.uptime_sec == 1
    assert db.query(SystemEvent).filter_by(event_type="scanner_online").count() == 1
    assert db.query(Observation).count() == 0

    timeout = parse_iso(scanner.last_seen_at) + timedelta(seconds=settings.scanner_offline_sec + 1)
    assert update_scanner_statuses(db, timeout) == 1
    db.commit()
    assert snapshot.invalidated and scanner.status == "offline"
    assert process_scanner_status(db, status_topic(), b"online")
    assert snapshot.invalidated
    assert process_telemetry(db, topic, telemetry_payload())
    assert not snapshot.invalidated
    assert process_scanner_status(db, status_topic(), b"offline")
    assert snapshot.invalidated


@pytest.mark.parametrize("scanner_id,body", [
    ("scanner_test", b"{bad"),
    ("scanner_test", telemetry_payload(scanner_id="different")),
    ("other", telemetry_payload(scanner_id="other")),
    ("scanner_test", telemetry_payload(ble_packets=-1)),
    ("scanner_test", telemetry_payload(uptime_sec=2**63)),
    ("scanner_test", telemetry_payload(ble_scanning="false")),
    ("scanner_test", telemetry_payload(wifi_rssi_dbm=1)),
    ("scanner_test", telemetry_payload(firmware_version="  ")),
    ("scanner_test", telemetry_payload(source="invalid")),
])
def test_bad_telemetry_cannot_confirm_contact(prepared_db, scanner_id, body):
    db = prepared_db
    topic = f"{settings.mqtt_topic_prefix}/scanners/{scanner_id}/telemetry"
    assert not process_telemetry(db, topic, body)
    assert not process_telemetry(db, status_topic(), telemetry_payload())
    assert db.get(Scanner, "scanner_test").last_seen_at is None
    assert db.query(ScannerTelemetry).count() == 0
    assert db.query(SystemEvent).filter_by(event_type="invalid_message").count() == 2


def test_scanner_status_changes_and_events(prepared_db):
    """Статусы offline и online должны записываться в БД."""

    offline_result = process_scanner_status(
        prepared_db,
        status_topic(),
        b"offline",
    )

    scanner = prepared_db.get(Scanner, "scanner_test")

    assert offline_result is True
    assert scanner.status == "offline"

    online_result = process_scanner_status(
        prepared_db,
        status_topic(),
        b"online",
    )

    assert online_result is True
    assert scanner.status == "online"
    assert scanner.last_seen_at is not None
    assert (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="scanner_offline")
        .count()
        == 1
    )

    assert (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="scanner_online")
        .count()
        == 1
    )


def test_invalid_scanner_status_is_rejected(prepared_db):
    """Неизвестное значение статуса должно отклоняться."""

    result = process_scanner_status(
        prepared_db,
        status_topic(),
        b"working",
    )

    scanner = prepared_db.get(Scanner, "scanner_test")

    assert result is False
    assert scanner.status == "unknown"

    assert (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="invalid_message")
        .count()
        == 1
    )


def test_unknown_scanner_status_is_rejected(prepared_db):
    """Статус неизвестного сканера не должен приниматься."""

    result = process_scanner_status(
        prepared_db,
        status_topic("unknown_scanner"),
        b"online",
    )

    assert result is False

    assert (
        prepared_db.query(SystemEvent)
        .filter_by(event_type="invalid_message")
        .count()
        == 1
    )
