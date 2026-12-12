from __future__ import annotations

import csv
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock
from io import StringIO
from datetime import datetime, timedelta, timezone

# The project settings require MQTT credentials even when only API routers are tested.
os.environ.setdefault("MQTT_USERNAME", "api-test")
os.environ.setdefault("MQTT_PASSWORD", "api-test-password")
os.environ.setdefault("DB_PATH", ":memory:")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db, set_sqlite_pragma
from app.models import Key, KeyStatus, Observation, Scanner, SystemEvent, Zone
from app.api import events, keys, reports, scanners, zones
from app.api.utils import db_timestamp
from app import mqtt_consumer
from app.status_worker import process_status_iteration
from tools.simulator import ScannerLink, SimSettings, load_replay


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    event.listen(engine, "connect", set_sqlite_pragma)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(keys.router)
    app.include_router(zones.router)
    app.include_router(scanners.router)
    app.include_router(events.router)
    app.include_router(reports.router)
    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client, TestingSession

    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def seed_zone(session_factory, zone_id="z_lab", title="Лаборатория"):
    db = session_factory()
    db.add(Zone(zone_id=zone_id, title=title, created_at=db_timestamp()))
    db.commit()
    db.close()


def seed_key(session_factory, *, beacon_id="bcn-1-1", title="Ключ 1", status="in_zone", zone_id="z_lab", last_seen_at=None):
    db = session_factory()
    key = Key(title=title, beacon_id=beacon_id, active=1, created_at=db_timestamp())
    db.add(key)
    db.flush()
    db.add(KeyStatus(
        key_id=key.key_id,
        current_zone_id=zone_id,
        status=status,
        last_seen_at=last_seen_at,
        confidence=0.9,
        updated_at=db_timestamp(),
    ))
    db.commit()
    key_id = key.key_id
    db.close()
    return key_id


def test_create_key_creates_no_data_status_and_duplicate_is_409(client):
    api, session_factory = client
    response = api.post("/api/keys", json={"title": "Ключ 1", "beacon_id": "bcn-1-1"})
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "no_data"
    assert body["beacon_id"] == "bcn-1-1"

    duplicate = api.post("/api/keys", json={"title": "Дубликат", "beacon_id": "bcn-1-1"})
    assert duplicate.status_code == 409

    db = session_factory()
    assert db.query(KeyStatus).count() == 1
    db.close()


def test_invalid_beacon_is_422(client):
    api, _ = client
    response = api.post("/api/keys", json={"title": "Ключ", "beacon_id": "not-a-beacon"})
    assert response.status_code == 422


def test_list_filters_and_get_key(client):
    api, session_factory = client
    seed_zone(session_factory)
    key_id = seed_key(session_factory)

    response = api.get("/api/keys?status=in_zone&zone_id=z_lab")
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["key_id"] == key_id
    assert api.get(f"/api/keys/{key_id}").status_code == 200
    assert api.get("/api/keys/999").status_code == 404
    assert api.get("/api/keys?status=unknown_status").status_code == 422


def test_update_key_and_duplicate_beacon(client):
    api, session_factory = client
    seed_zone(session_factory)
    first_id = seed_key(session_factory)
    second_id = seed_key(session_factory, beacon_id="bcn-1-2", title="Ключ 2")

    response = api.put(f"/api/keys/{first_id}", json={"title": "Новое имя", "active": False})
    assert response.status_code == 200
    assert response.json()["title"] == "Новое имя"
    assert response.json()["active"] is False

    duplicate = api.put(f"/api/keys/{first_id}", json={"beacon_id": "bcn-1-2"})
    assert duplicate.status_code == 409
    assert api.put("/api/keys/999", json={"title": "Нет такого"}).status_code == 404


def test_zone_crud_and_counts(client):
    api, session_factory = client
    seed_zone(session_factory)
    seed_key(session_factory)
    scanner_response = api.post("/api/scanners", json={
        "scanner_id": "scanner_01", "title": "Сканер 1", "zone_id": "z_lab"
    })
    assert scanner_response.status_code == 201

    listed = api.get("/api/zones").json()
    assert listed[0]["scanners_count"] == 1
    assert listed[0]["keys_count"] == 1

    created = api.post("/api/zones", json={"zone_id": "z_storage", "title": "Хранение"})
    assert created.status_code == 201
    assert api.post("/api/zones", json={"zone_id": "z_storage", "title": "Дубль"}).status_code == 409
    updated = api.put("/api/zones/z_storage", json={"title": "Склад", "floor": 1})
    assert updated.status_code == 200
    assert updated.json()["title"] == "Склад"
    assert api.put("/api/zones/missing", json={"title": "Нет"}).status_code == 404


def test_scanner_crud_and_zone_validation(client):
    api, session_factory = client
    seed_zone(session_factory)

    created = api.post("/api/scanners", json={
        "scanner_id": "scanner_01", "title": "Сканер 1", "zone_id": "z_lab"
    })
    assert created.status_code == 201
    assert created.json()["status"] == "unknown"
    assert api.post("/api/scanners", json={
        "scanner_id": "scanner_01", "title": "Дубль", "zone_id": "z_lab"
    }).status_code == 409
    assert api.post("/api/scanners", json={
        "scanner_id": "scanner_02", "title": "Неизвестная зона", "zone_id": "missing"
    }).status_code == 404

    update = api.put("/api/scanners/scanner_01", json={"title": "Обновлённый", "zone_id": "z_lab"})
    assert update.status_code == 200
    assert update.json()["title"] == "Обновлённый"
    assert api.put("/api/scanners/missing", json={"title": "Нет"}).status_code == 404
    assert len(api.get("/api/scanners").json()) == 1


@pytest.fixture()
def monitored_board(client, monkeypatch):
    api, sessions = client
    seed_zone(sessions)
    api.post("/api/scanners", json={"scanner_id": "s1", "title": "Плата", "zone_id": "z_lab"})
    now = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(scanners, "utc_now", lambda: now)
    monkeypatch.setattr(mqtt_consumer, "utc_now", lambda: now)
    monkeypatch.setattr(mqtt_consumer, "SessionLocal", sessions)
    monkeypatch.setattr(scanners.settings, "scanner_telemetry_stale_sec", 45)
    monkeypatch.setattr(scanners.settings, "scanner_weak_wifi_dbm", -75)
    return api, sessions, now


def test_simulator_to_mqtt_to_scanner_api(monitored_board, monkeypatch):
    api, _, now = monitored_board
    manager = mqtt_consumer.MQTTManager()
    broker = Mock()
    manager._on_connect(broker, None, None, 0, None)
    prefix = scanners.settings.mqtt_topic_prefix
    assert (f"{prefix}/scanners/+/telemetry", 0) in broker.subscribe.call_args.args[0]
    link = ScannerLink("s1", SimSettings(mqtt_topic_prefix=prefix), weak_wifi=True)

    def deliver(topic, payload, *, retain=False, qos=0):
        message = SimpleNamespace(topic=topic, payload=payload.encode(), retain=retain)
        manager._on_message(broker, None, message)

    def read():
        return api.get("/api/scanners").json()[0]

    deliver(link.status_topic, "online", retain=True)
    assert read()["status"] == "unknown"
    deliver(link.status_topic, "offline", retain=True)
    assert api.get("/api/scanners?hours=1").json()[0]["outages"]["disconnects"] == 0
    deliver(link.status_topic, "online")
    assert read()["telemetry"] is None and read()["alerts"] == []
    link.connected.set()
    monkeypatch.setattr(link.client, "publish", deliver)
    link.publish_telemetry()
    board = read()
    assert board["telemetry"]["source"] == "simulator" and board["outages"] is None
    assert board["alerts"] == ["weak_wifi"]
    body = dict(scanner_id="s1", firmware_version="1.1.0", uptime_sec=10,
                wifi_rssi_dbm=-75, ble_packets=0, ble_scanning=True)
    deliver(link.telemetry_topic, json.dumps(body), retain=True)
    assert read()["alerts"] == ["weak_wifi"]
    deliver(link.telemetry_topic, json.dumps(body))
    assert read()["alerts"] == []
    deliver(link.telemetry_topic, json.dumps({**body, "wifi_rssi_dbm": -76, "ble_scanning": False}))
    assert read()["alerts"] == ["ble_stopped", "weak_wifi"]
    monkeypatch.setattr(scanners, "utc_now", lambda: now + timedelta(seconds=45))
    assert not read()["telemetry"]["stale"]
    monkeypatch.setattr(scanners, "utc_now", lambda: now + timedelta(seconds=46))
    assert read()["alerts"] == ["telemetry_stale"]
    deliver(link.status_topic, "offline")
    assert read()["alerts"] == ["offline"] and read()["telemetry"]["stale"]
    deliver(link.status_topic, "online")
    assert read()["alerts"] == ["telemetry_stale"]


def test_scanner_downtime_clips_intervals_and_counts_transitions(monitored_board):
    api, sessions, now = monitored_board
    with sessions.begin() as db:
        def add(minutes, event_type, source="status_topic", board="s1"):
            db.add(SystemEvent(object_id=board, event_type=event_type,
                               created_at=db_timestamp(now + timedelta(minutes=minutes)),
                               payload=json.dumps({"source": source})))

        add(-70, "scanner_offline")
        add(-55, "scanner_online")
        add(-42, "scanner_offline")
        add(-41, "scanner_offline")
        add(-34, "scanner_online")
        add(-20, "scanner_offline", board="s2")
        add(-2, "scanner_offline", source="timeout")
        for _ in range(60):
            add(-1, "invalid_message")
        add(1, "scanner_online")

    assert api.get("/api/scanners?hours=1").json()[0]["outages"] == {
        "hours": 1, "disconnects": 2, "downtime_sec": 900, "longest_sec": 480,
        "last_disconnect_at": db_timestamp(now - timedelta(minutes=2)), "last_source": "timeout",
    }
    daily = api.get("/api/scanners?hours=24").json()[0]["outages"]
    assert (daily["disconnects"], daily["downtime_sec"], daily["longest_sec"]) == (3, 1500, 900)
    for hours in [0, 721]:
        assert api.get(f"/api/scanners?hours={hours}").status_code == 422


def test_scanner_period_boundaries_and_independent_boards(monitored_board):
    api, sessions, now = monitored_board
    for sid in ("s2", "s3", "s4"):
        api.post("/api/scanners", json={"scanner_id": sid, "title": sid, "zone_id": "z_lab"})
    with sessions.begin() as db:
        for sid, seconds, status in [
            ("s1", 3601, "offline"), ("s1", 3600, "online"),
            ("s2", 3600, "offline"), ("s2", 0, "online"),
            ("s3", 4000, "offline"),
        ]:
            db.add(SystemEvent(object_id=sid, event_type="scanner_" + status,
                               created_at=db_timestamp(now - timedelta(seconds=seconds))))
    result = {s["scanner_id"]: s["outages"] for s in api.get("/api/scanners?hours=1").json()}
    assert result["s1"] == result["s4"]
    assert result["s1"]["last_disconnect_at"] is None
    assert result["s2"]["disconnects"] == 1
    assert result["s3"]["disconnects"] == 0
    assert result["s2"]["downtime_sec"] == result["s3"]["downtime_sec"] == 3600
    assert result["s3"]["last_disconnect_at"] == db_timestamp(now - timedelta(seconds=4000))


def test_missing_report_includes_stale_and_no_data_but_not_recent_in_zone(client):
    api, session_factory = client
    seed_zone(session_factory)
    stale = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    seed_key(session_factory, beacon_id="bcn-1-1", status="in_zone", last_seen_at=stale)
    seed_key(session_factory, beacon_id="bcn-1-2", status="temporarily_lost", last_seen_at=db_timestamp())
    seed_key(session_factory, beacon_id="bcn-1-3", status="no_data", zone_id=None)
    seed_key(session_factory, beacon_id="bcn-1-4", status="in_zone", last_seen_at=db_timestamp())

    response = api.get("/api/reports/missing?minutes=10")
    assert response.status_code == 200
    ids = {item["key_id"] for item in response.json()["keys"]}
    assert len(ids) == 3


def test_history_includes_observations_and_changes(client):
    api, session_factory = client
    seed_zone(session_factory)
    api.post("/api/scanners", json={"scanner_id": "scanner_01", "title": "Сканер", "zone_id": "z_lab"})
    key_id = seed_key(session_factory)
    db = session_factory()
    key = db.get(Key, key_id)
    now = datetime.now(timezone.utc)
    stamp = (now - timedelta(minutes=5)).isoformat()
    db.add(Observation(
        beacon_id=key.beacon_id,
        scanner_id="scanner_01",
        zone_id="z_lab",
        observed_at=stamp,
        received_at=stamp,
        rssi_dbm=-61,
        packets=3,
    ))
    db.add(SystemEvent(
        event_type="zone_changed",
        object_id=str(key_id),
        created_at=stamp,
        payload='{"from_zone_id":"z_corridor","to_zone_id":"z_lab"}',
    ))
    db.add(SystemEvent(
        event_type="status_changed",
        object_id=str(key_id),
        created_at=stamp,
        payload='{"from":"low_confidence","to":"in_zone"}',
    ))
    db.commit()
    db.close()

    response = api.get(f"/api/keys/{key_id}/history")
    assert response.status_code == 200
    body = response.json()
    assert len(body["observations"]) == 1
    assert body["zone_changes"][0]["to_zone_id"] == "z_lab"
    assert body["status_changes"][0]["to"] == "in_zone"
    assert body["observations_truncated"] is False


def test_history_validates_range_and_caps_observations(client):
    api, session_factory = client
    seed_zone(session_factory)
    api.post("/api/scanners", json={"scanner_id": "scanner_01", "title": "Сканер", "zone_id": "z_lab"})
    key_id = seed_key(session_factory)
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    db = session_factory()
    key = db.get(Key, key_id)
    for i in range(5001):
        db.add(Observation(
            beacon_id=key.beacon_id,
            scanner_id="scanner_01",
            zone_id="z_lab",
            observed_at=(now - timedelta(seconds=5001-i)).isoformat(),
            received_at=stamp,
            rssi_dbm=-60,
            packets=1,
        ))
    db.commit()
    db.close()

    bad_range = api.get(
        f"/api/keys/{key_id}/history?from=2026-10-28T10:00:00Z&to=2026-10-28T09:00:00Z"
    )
    assert bad_range.status_code == 422
    start = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    end = (now + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
    response = api.get(f"/api/keys/{key_id}/history?from={start}&to={end}")
    assert response.status_code == 200
    assert len(response.json()["observations"]) == 5000
    assert response.json()["observations_truncated"] is True
    points = response.json()["observations"]
    assert points[0]["observed_at"] == (now - timedelta(seconds=5001)).isoformat().replace("+00:00", "Z")
    assert points[-1]["observed_at"] == (now - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
    period = {"from": start, "to": end}
    report = api.get("/api/reports/analytics", params=period).json()
    assert report["keys"][0]["signals"][0]["observations"] == 5001
    raw = api.get("/api/reports/observations.csv", params=period)
    assert len(list(csv.DictReader(StringIO(raw.content.decode("utf-8-sig"))))) == 5001


@pytest.fixture()
def tracked_key(client):
    api, sessions = client
    seed_zone(sessions)
    key_id = seed_key(sessions)
    stamp = "2026-10-28T10:00:00Z"
    with sessions.begin() as db:
        db.add(Scanner(scanner_id="scanner_01", title="Сканер", zone_id="z_lab", created_at=stamp))
        db.flush()
        for _ in range(3):
            db.add(Observation(beacon_id="bcn-1-1", scanner_id="scanner_01", zone_id="z_lab",
                               observed_at=stamp, received_at=stamp, rssi_dbm=-60))
        db.add(SystemEvent(event_type="zone_changed", object_id="bcn-1-1", created_at=stamp,
                           payload='{"from":null,"to":"z_lab"}'))
        db.add(SystemEvent(event_type="status_changed", object_id=str(key_id), created_at=stamp,
                           payload='{"from":"no_data","to":"in_zone"}'))
    return api, sessions, key_id


@pytest.mark.parametrize("start,end,expected", [
    ("09:59:59Z", "10:00:00Z", 1),
    ("13:00:00+03:00", "13:00:01+03:00", 1),
    ("10:00:00.500Z", "10:00:01Z", 0),
    ("09:59:59Z", "09:59:59.999Z", 0),
])
def test_history_boundaries(tracked_key, start, end, expected):
    api, _, key_id = tracked_key
    params = {"from": "2026-10-28T" + start, "to": "2026-10-28T" + end}
    body = api.get(f"/api/keys/{key_id}/history", params=params).json()
    assert len(body["observations"]) == expected * 3
    assert len(body["zone_changes"]) == len(body["status_changes"]) == expected


def test_change_beacon_preserves_history(tracked_key):
    api, sessions, key_id = tracked_key
    with sessions.begin() as db:
        db.add(SystemEvent(event_type="unknown_beacon", object_id="bcn-1-1",
                           created_at="2026-10-28T09:00:00Z"))
    url = f"/api/keys/{key_id}"
    assert api.put(url, json={"beacon_id": "bcn-8-2"}).status_code == 200
    history = api.get(url + "/history?from=2026-10-28T09:00:00Z&to=2026-10-28T11:00:00Z").json()
    assert len(history["observations"]) == 3
    assert history["zone_changes"][0]["to_zone_id"] == "z_lab"
    with sessions() as db:
        assert db.query(Observation).filter_by(beacon_id="bcn-8-2").count() == 3
        assert db.query(SystemEvent).filter_by(event_type="unknown_beacon").one().object_id == "bcn-1-1"


def test_disable_and_resume_within_one_second(tracked_key, monkeypatch):
    api, sessions, key_id = tracked_key
    url = f"/api/keys/{key_id}"
    now = datetime(2026, 10, 28, 10, tzinfo=timezone.utc)
    monkeypatch.setattr(keys, "utc_now", lambda: now)
    for _ in range(2):
        key = api.put(url, json={"active": False}).json()
        assert key["status"] == "inactive"
        assert key["zone"] is key["last_seen_at"] is key["confidence"] is None
    assert len(api.get("/api/keys?status=inactive").json()) == 1
    assert not api.get("/api/reports/missing").json()["keys"]
    assert api.put(url, json={"active": True}).json()["status"] == "no_data"
    with sessions() as db:
        process_status_iteration(db, now)
        assert db.get(KeyStatus, key_id).status == "no_data"
        for _ in range(3):
            db.add(Observation(beacon_id="bcn-1-1", scanner_id="scanner_01", zone_id="z_lab",
                               observed_at=db_timestamp(now), received_at=db_timestamp(now), rssi_dbm=-60))
        db.commit()
        process_status_iteration(db, now)
        assert db.get(KeyStatus, key_id).status == "in_zone"
    history = api.get(url + "/history?from=2026-10-28T10:00:00Z&to=2026-10-28T10:00:01Z").json()
    assert [s["to"] for s in history["status_changes"]] == ["in_zone", "inactive", "no_data", "in_zone"]
    assert len(history["observations"]) == 6


def test_history_initial_state_before_period_not_limited_to_500_events(tracked_key, monkeypatch):
    api, sessions, key_id = tracked_key
    url = f"/api/keys/{key_id}"
    monkeypatch.setattr(keys, "utc_now", lambda: datetime(2026, 10, 28, 11, tzinfo=timezone.utc))
    api.put(url, json={"active": False})
    with sessions.begin() as db:
        db.add_all(SystemEvent(event_type="unknown_beacon", object_id="bcn-1-1",
                               created_at="2026-10-28T11:01:00Z") for _ in range(501))
    before = api.get(url + "/history?from=2026-10-28T10:00:00.500Z&to=2026-10-28T10:30:00Z").json()
    assert before["initial_status"] == "in_zone" and before["initial_zone_id"] == "z_lab"
    assert datetime.fromisoformat(before["from"].replace("Z", "+00:00")).microsecond == 500000
    after = api.get(url + "/history?from=2026-10-28T11:05:00Z&to=2026-10-28T11:30:00Z").json()
    assert after["initial_status"] == "inactive" and after["initial_zone_id"] is None
    assert after["status_changes"] == after["zone_changes"] == []


def test_events_filter_and_newest_first(client):
    api, session_factory = client
    db = session_factory()
    db.add_all([
        SystemEvent(event_type="scanner_online", object_id="scanner_01", created_at="2026-10-28T10:00:00+00:00", payload='{}'),
        SystemEvent(event_type="scanner_offline", object_id="scanner_01", created_at="2026-10-28T10:01:00+00:00", payload='{}'),
    ])
    db.commit()
    db.close()
    response = api.get("/api/events?limit=1&event_type=scanner_offline")
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["event_type"] == "scanner_offline"


PERIOD = {"from": "2026-10-28T13:00:00+03:00", "to": "2026-10-28T10:01:00Z"}


def test_analytics_splits_scanners_and_keys(tracked_key):
    api, sessions, key_id = tracked_key
    second = seed_key(sessions, beacon_id="bcn-1-2", title="Второй")
    with sessions.begin() as db:
        db.add(Scanner(scanner_id="scanner_02", title="Вторая плата", zone_id="z_lab"))
        db.flush()
        for beacon, rssi in [("bcn-1-1", -70), ("bcn-1-1", -80), ("bcn-1-2", -42)]:
            db.add(Observation(beacon_id=beacon, scanner_id="scanner_02", zone_id="z_lab",
                               observed_at=PERIOD["to"], received_at=PERIOD["to"], rssi_dbm=rssi, packets=2))
    data = api.get("/api/reports/analytics", params=PERIOD).json()
    assert data["from"] == "2026-10-28T10:00:00Z"
    first, other = data["keys"]
    assert first["key_id"] == key_id and other["key_id"] == second
    assert first["signals"][0]["stddev_dbm"] == 0
    assert other["signals"] == []
    assert first["status_changes"][0]["to"] == "in_zone"
    later = {"from": PERIOD["to"], "to": "2026-10-28T10:01:00.500Z"}
    first, other = api.get("/api/reports/analytics", params=later).json()["keys"]
    assert first["initial_zone_id"] == "z_lab" and first["initial_status"] == "in_zone"
    assert first["status_changes"] == first["zone_changes"] == []
    assert first["signals"] == [{
        "scanner_id": "scanner_02", "scanner_title": "Вторая плата", "observations": 2,
        "packets": 4, "min_dbm": -80, "max_dbm": -70, "mean_dbm": -75, "stddev_dbm": 5,
    }]
    assert other["signals"][0]["stddev_dbm"] is None
    assert api.get("/api/reports/analytics", params={**later, "key_id": second}).json()["keys"] == [other]


def test_export_is_ordered_filtered_and_can_be_replayed(tracked_key, tmp_path):
    api, sessions, key_id = tracked_key
    seed_key(sessions, beacon_id="bcn-1-2")
    with sessions.begin() as db:
        for second, beacon, rssi in [(60, 1, -70), (8, 1, -80), (4, 2, -40), (3, 1, -45), (3, 1, -65)]:
            stamp = (datetime(2026, 10, 28, 10, tzinfo=timezone.utc) + timedelta(seconds=second)).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            db.add(Observation(beacon_id=f"bcn-1-{beacon}", scanner_id="scanner_01", zone_id="z_lab",
                               observed_at=stamp, received_at=stamp, rssi_dbm=rssi, packets=3))
    params = {**PERIOD, "key_id": key_id, "from": "2026-10-28T10:00:00.100Z"}
    response = api.get("/api/reports/observations.csv", params=params)
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    lines = response.content.decode("utf-8-sig").splitlines()
    assert lines[0] == "observed_at,scanner_id,zone_id,beacon_id,rssi_dbm,packets"
    assert [int(r["rssi_dbm"]) for r in csv.DictReader(lines)] == [-45, -65, -80]
    path = tmp_path / "replay.csv"
    path.write_bytes(response.content)
    replay = load_replay(path)
    assert (replay[-1].at - replay[0].at).total_seconds() == 5
    assert all(r.beacon_id == "bcn-1-1" and r.packets == 3 for r in replay)


@pytest.mark.parametrize("endpoint", ["analytics", "observations.csv"])
def test_report_validation_and_empty_period(client, endpoint):
    api, _ = client
    url = "/api/reports/" + endpoint
    assert api.get(url, params={**PERIOD, "from": "bad"}).status_code == 422
    assert api.get(url, params={**PERIOD, "from": PERIOD["to"]}).status_code == 422
    assert api.get(url, params={**PERIOD, "key_id": 88}).status_code == 404
    empty = api.get(url, params=PERIOD)
    if endpoint == "analytics":
        assert empty.json()["keys"] == []
    else:
        assert len(empty.content.decode("utf-8-sig").splitlines()) == 1
