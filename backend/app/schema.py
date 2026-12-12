"""Инициализация и обновление схемы SQLite из tools/init_db.py."""

from pathlib import Path

from sqlalchemy import Connection, Engine, inspect
from sqlalchemy.orm import Session

from app.db import Base, PROJECT_ROOT
from app.key_state import reset_tracking
from app.models import Key, KeyStatus
from app.timeutil import to_iso, utc_now
from tools.backup_db import backup_database

SCHEMA_VERSION = 2


def require_current_schema(engine: Engine) -> None:
    with engine.connect() as conn:
        if conn.exec_driver_sql("PRAGMA user_version").scalar_one() != SCHEMA_VERSION:
            raise RuntimeError("Проверьте DB_PATH и выполните python tools/init_db.py --schema-only из backend")


def _rebuild_legacy_tables(conn: Connection, existing: set[str]) -> None:
    """SQLite требует пересоздать таблицы для изменения CHECK и внешних ключей."""
    tables = [t for t in Base.metadata.sorted_tables if t.name in existing]
    schema = inspect(conn)
    if existing != {t.name for t in tables} or schema.get_view_names() or conn.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type='trigger'"
    ).first():
        raise RuntimeError("Обнаружены дополнительные объекты БД. Нужна ручная миграция.")

    # В базе из прежнего schema.sql счётчик мог быть больше максимального id.
    sequences = (conn.exec_driver_sql("SELECT name, seq FROM sqlite_sequence").all()
                 if schema.has_table("sqlite_sequence") else [])
    columns = {}
    for table in tables:
        names = [col["name"] for col in schema.get_columns(table.name)]
        expected = set(table.columns.keys())
        if table.name == "key_status":
            expected.discard("observation_floor_id")
        if set(names) not in (expected, set(table.columns.keys())):
            raise RuntimeError(f"Нестандартные столбцы в {table.name}. Нужна ручная миграция.")
        columns[table.name] = names
        if {idx["name"] for idx in schema.get_indexes(table.name)} - {i.name for i in table.indexes}:
            raise RuntimeError(f"Нестандартные индексы в {table.name}. Нужна ручная миграция.")

    # Имена таблиц и столбцов сверены с метаданными моделей.
    for table in tables:
        for index in table.indexes:
            index.drop(conn, checkfirst=True)
        conn.exec_driver_sql(f'ALTER TABLE "{table.name}" RENAME TO "old_{table.name}"')
    Base.metadata.create_all(conn)

    raw = conn.connection.driver_connection
    raw.create_function("utc_seconds", 1, lambda value: to_iso(value) if value is not None else None)
    try:
        for table in tables:
            names = columns[table.name]
            fields = ", ".join(f'"{name}"' for name in names)
            values = ", ".join(
                f'utc_seconds("{name}")' if name.endswith("_at") else f'"{name}"'
                for name in names
            )
            conn.exec_driver_sql(
                f'INSERT INTO "{table.name}" ({fields}) SELECT {values} FROM "old_{table.name}"'
            )
    finally:
        raw.create_function("utc_seconds", 1, None)

    for table in reversed(tables):
        conn.exec_driver_sql(f'DROP TABLE "old_{table.name}"')
    for name, sequence in sequences:
        conn.exec_driver_sql("UPDATE sqlite_sequence SET seq = max(seq, ?) WHERE name = ?",
                             (sequence, name))


def repair_key_statuses(db: Session) -> None:
    now = utc_now()
    for key, status in db.query(Key, KeyStatus).outerjoin(KeyStatus, KeyStatus.key_id == Key.key_id):
        if not key.active and (not status or status.status != "inactive"):
            reset_tracking(db, key, False, now)
        elif status is None:
            db.add(KeyStatus(key_id=key.key_id, status="no_data", updated_at=to_iso(now)))


def initialize_schema(engine: Engine, backup_dir: Path = PROJECT_ROOT / "backups") -> Path | None:
    backup = None
    with engine.begin() as conn:
        # Явный BEGIN включает в откат и переименование таблиц, и копирование строк.
        if not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        version = conn.exec_driver_sql("PRAGMA user_version").scalar_one()
        if version not in (0, 1, SCHEMA_VERSION):
            raise RuntimeError(f"Неподдерживаемая версия БД {version}")
        existing = set(inspect(conn).get_table_names())
        if version < SCHEMA_VERSION and existing:
            backup = backup_database(Path(engine.url.database), backup_dir)
            print(f"Копия до обновления сохранена в {backup}")
        if version == 0 and existing:
            _rebuild_legacy_tables(conn, existing)
        else:
            # Для версии 1 достаточно добавить таблицу последних измерений.
            Base.metadata.create_all(conn)
        with Session(bind=conn) as db, db.begin():
            repair_key_statuses(db)
        if conn.exec_driver_sql("PRAGMA foreign_key_check").first():
            raise RuntimeError("Нарушена целостность связей в SQLite")
        conn.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return backup
