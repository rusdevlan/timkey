import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

os.environ.setdefault("MQTT_USERNAME", "db-test")
os.environ.setdefault("MQTT_PASSWORD", "db-test-password")

from app.db import set_sqlite_pragma
from app.main import file_logging
from app.models import Key, KeyStatus, Observation, Scanner, ScannerTelemetry, SystemEvent, Zone
from app.schema import initialize_schema, require_current_schema
from tools import export_observations, init_db
from tools.backup_db import backup_database
from tools.seed import seed_pilot


@pytest.fixture()
def engine(tmp_path):
    database = create_engine(f"sqlite:///{tmp_path / 'тестовая база.db'}")
    event.listen(database, "connect", set_sqlite_pragma)
    try:
        yield database
    finally:
        database.dispose()


def legacy_database(engine):
    # Исходные столбцы ORM, до введения CHECK и каскадной смены beacon_id.
    with closing(sqlite3.connect(engine.url.database)) as db:
        db.executescript("""
            CREATE TABLE zones(zone_id TEXT PRIMARY KEY,title TEXT,floor INTEGER,description TEXT,created_at TEXT);
            CREATE TABLE scanners(scanner_id TEXT PRIMARY KEY,title TEXT,zone_id TEXT REFERENCES zones(zone_id),
                status TEXT,last_seen_at TEXT,created_at TEXT);
            CREATE TABLE keys(key_id INTEGER PRIMARY KEY,title TEXT,beacon_id TEXT UNIQUE,
                active INTEGER,note TEXT,created_at TEXT);
            CREATE TABLE observations(id INTEGER PRIMARY KEY,beacon_id TEXT REFERENCES keys(beacon_id),
                scanner_id TEXT REFERENCES scanners(scanner_id),zone_id TEXT REFERENCES zones(zone_id),
                observed_at TEXT,received_at TEXT,rssi_dbm INTEGER,packets INTEGER,battery_percent INTEGER);
            CREATE TABLE key_status(key_id INTEGER PRIMARY KEY REFERENCES keys(key_id),
                current_zone_id TEXT REFERENCES zones(zone_id),status TEXT,last_seen_at TEXT,
                confidence REAL,updated_at TEXT);
            CREATE TABLE system_events(id INTEGER PRIMARY KEY,event_type TEXT,object_id TEXT,
                created_at TEXT,payload TEXT);
            INSERT INTO zones VALUES ('z_lab','Моя комната',2,NULL,'2026-10-28T13:00:00+03:00');
            INSERT INTO scanners VALUES ('scanner_01','Плата','z_lab','online',NULL,'2026-10-28T10:00:00Z');
            INSERT INTO keys VALUES (8,'Мой ключ','bcn-1-1',1,'заметка','2026-10-28T10:00:00.500000+00:00');
            INSERT INTO keys VALUES (9,'Выключен','bcn-1-2',0,NULL,'2026-10-28T10:00:00Z');
            INSERT INTO observations VALUES (42,'bcn-1-1','scanner_01','z_lab',
                '2026-10-28T10:00:00Z','2026-10-28T10:00:00Z',-58,2,68);
            INSERT INTO key_status VALUES (9,'z_lab','in_zone',NULL,0.7,'2026-10-28T10:00:00Z');
            INSERT INTO system_events VALUES (17,'scanner_online','scanner_01','2026-10-28T10:00:00Z','{}');
        """)


def test_upgrade_preserves_data_and_backup(engine, tmp_path):
    legacy_database(engine)
    with pytest.raises(RuntimeError, match="init_db"):
        require_current_schema(engine)
    backup = initialize_schema(engine, tmp_path / "copies")
    require_current_schema(engine)
    assert initialize_schema(engine, tmp_path / "copies") is None
    with closing(sqlite3.connect(backup)) as original:
        assert original.execute("PRAGMA user_version").fetchone() == (0,)
        assert original.execute("SELECT status FROM key_status").fetchall() == [("in_zone",)]
        assert original.execute("SELECT id,beacon_id FROM observations").fetchall() == [(42, "bcn-1-1")]

    with Session(engine) as db:
        assert db.get(Zone, "z_lab").created_at == "2026-10-28T10:00:00Z"
        assert db.get(Key, 8).note == "заметка"
        assert db.get(KeyStatus, 8).status == "no_data"
        assert db.get(KeyStatus, 9).status == "inactive"
        assert db.get(KeyStatus, 9).current_zone_id is None
        assert db.get(SystemEvent, 17).event_type == "scanner_online"
        assert db.query(SystemEvent).filter_by(event_type="status_changed").count() == 1
        db.get(Key, 8).beacon_id = "bcn-2-2"
        db.commit()
        obs = db.get(Observation, 42)
        assert (obs.beacon_id, obs.zone_id, obs.rssi_dbm, obs.battery_percent) == ("bcn-2-2", "z_lab", -58, 68)
    indexes = {i["name"] for t in ("observations", "system_events") for i in inspect(engine).get_indexes(t)}
    assert indexes == {"ix_obs_beacon_time", "ix_obs_scanner_time", "ix_events_object_time"}


def test_failed_upgrade_rolls_back_ddl_and_rows(engine, tmp_path):
    legacy_database(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE observations SET packets=0")
    with pytest.raises(IntegrityError):
        initialize_schema(engine, tmp_path / "copies")
    assert len(list((tmp_path / "copies").glob("*.db"))) == 1
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA user_version").scalar_one() == 0
        assert conn.exec_driver_sql("SELECT id, packets FROM observations").all() == [(42, 0)]
        assert conn.exec_driver_sql("SELECT status FROM key_status").all() == [("in_zone",)]
        assert not any(t.startswith("old_") for t in inspect(conn).get_table_names())


def test_upgrade_keeps_autoincrement_and_checks_new_rows(engine, tmp_path):
    with engine.begin() as conn:
        conn.exec_driver_sql("""CREATE TABLE keys(key_id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,beacon_id TEXT UNIQUE,active INTEGER,note TEXT,created_at TEXT)""")
        conn.exec_driver_sql("INSERT INTO keys(key_id) VALUES(80)")
        conn.exec_driver_sql("DELETE FROM keys WHERE key_id=80")
    initialize_schema(engine, tmp_path / "copies")
    with Session(engine) as db:
        key = Key(title="Ключ", beacon_id="bcn-3-7")
        db.add(key)
        db.flush()
        assert key.key_id == 81
        key.active = 2
        with pytest.raises(IntegrityError):
            db.flush()


def test_upgrade_v1_adds_telemetry_and_keeps_scanners(engine, tmp_path):
    initialize_schema(engine)
    with engine.begin() as conn:
        ScannerTelemetry.__table__.drop(conn)
        conn.exec_driver_sql("PRAGMA user_version=1")
        conn.exec_driver_sql("INSERT INTO zones(zone_id,title) VALUES ('z_201','Кабинет 201')")
        conn.exec_driver_sql("INSERT INTO scanners(scanner_id,title,zone_id) VALUES ('s','Плата','z_201')")
    with pytest.raises(RuntimeError):
        require_current_schema(engine)
    backup = initialize_schema(engine, tmp_path / "copies")
    with closing(sqlite3.connect(backup)) as before:
        assert before.execute("PRAGMA user_version").fetchone() == (1,)
        assert before.execute("SELECT zone_id FROM scanners").fetchone() == ("z_201",)
        assert not before.execute("SELECT name FROM sqlite_master WHERE name='scanner_telemetry'").fetchall()
    require_current_schema(engine)
    with Session(engine) as db:
        assert db.get(Scanner, "s").zone_id == "z_201"
        assert db.query(ScannerTelemetry).count() == 0
    assert initialize_schema(engine, tmp_path / "copies") is None


def test_unknown_schema_version_is_not_downgraded(engine, tmp_path):
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA user_version=9")
    with pytest.raises(RuntimeError, match="версия"):
        initialize_schema(engine, tmp_path / "copies")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA user_version").scalar_one() == 9
        assert not inspect(conn).get_table_names()


def test_init_repairs_interrupted_seed_and_preserves_edits(engine, monkeypatch):
    sessions = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(init_db, "engine", engine)
    monkeypatch.setattr(init_db, "SessionLocal", sessions)
    init_db.init_db(schema_only=True)
    with sessions.begin() as db:
        assert db.query(Zone).count() == 0
        db.add(Zone(zone_id="z_lab", title="Моя лаборатория"))
        db.flush()
        db.add(Scanner(scanner_id="scanner_01", zone_id="z_lab", title="Моя плата"))
    init_db.init_db()
    with sessions.begin() as db:
        seed_pilot(db)
        db.query(Key).filter_by(beacon_id="bcn-1-1").one().beacon_id = "bcn-8-4"
    init_db.init_db()
    with sessions() as db:
        assert [db.query(t).count() for t in (Zone, Scanner, Key, KeyStatus)] == [3, 3, 3, 3]
        assert db.get(Zone, "z_lab").title == "Моя лаборатория"
        assert db.get(Scanner, "scanner_01").zone_id == "z_lab"
        assert db.query(KeyStatus).filter_by(status="no_data").count() == 3
        assert db.query(Key).filter_by(beacon_id="bcn-8-4").count() == 1


def test_seed_failure_leaves_no_partial_data(engine):
    initialize_schema(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("""CREATE TRIGGER reject_status BEFORE INSERT ON key_status
                              BEGIN SELECT RAISE(ABORT,'test'); END""")
    with pytest.raises(IntegrityError), Session(engine) as db, db.begin():
        seed_pilot(db)
    with Session(engine) as db:
        assert [db.query(t).count() for t in (Zone, Scanner, Key, KeyStatus)] == [0, 0, 0, 0]


def test_backup_includes_wal_and_never_overwrites(engine, tmp_path):
    source = Path(engine.url.database)
    copies = tmp_path / "copies"
    with pytest.raises(sqlite3.OperationalError):
        backup_database(source, copies)
    assert not source.exists()
    initialize_schema(engine)
    with Session(engine) as db:
        seed_pilot(db)
        db.commit()
        assert Path(str(source) + "-wal").exists()
        first = backup_database(source, copies)
        db.get(Zone, "z_lab").title = "Зал"
        db.commit()
        second = backup_database(source, copies)
    assert first != second
    for path, title in ((first, "Лаборатория"), (second, "Зал")):
        with closing(sqlite3.connect(path)) as copy:
            assert copy.execute("SELECT title FROM zones WHERE zone_id='z_lab'").fetchone() == (title,)


def test_rotating_log_keeps_one_handler_per_start(tmp_path):
    for _ in range(2):
        with file_logging(tmp_path):
            logging.getLogger("timkey.test").info("Проверка")
    assert (tmp_path / "timkey.log").read_text(encoding="utf-8").count("Проверка") == 2


def test_csv_command_preserves_existing_file_and_validates_dates(engine, tmp_path, monkeypatch):
    initialize_schema(engine)
    monkeypatch.setattr(export_observations, "engine", engine)
    monkeypatch.setattr(export_observations, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(export_observations, "DB_FILE", Path(engine.url.database))
    with Session(engine) as db, db.begin():
        seed_pilot(db)
        db.add(Observation(beacon_id="bcn-1-1", scanner_id="scanner_01", zone_id="z_storage",
                           observed_at="2026-01-01T10:00:00Z", received_at="2026-01-01T10:00:00Z",
                           rssi_dbm=-65, packets=2))
    path = tmp_path / "опыт.csv"
    args = ["--from", "2026-01-01T10:00:00Z", "--to", "2026-01-01T11:00:00Z", "--out", str(path)]
    with pytest.raises(SystemExit):
        export_observations.main([*args, "--to", "bad"])
    assert not path.exists()
    export_observations.main(args)
    with pytest.raises(SystemExit):
        export_observations.main(args)
    assert path.read_text(encoding="utf-8-sig").splitlines()[1:] == [
        "2026-01-01T10:00:00Z,scanner_01,z_storage,bcn-1-1,-65,2"
    ]
