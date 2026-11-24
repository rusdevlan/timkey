from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker, declarative_base

from .config import settings


# Корень проекта Timkey
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Получаем путь к базе данных
configured_db_path = Path(settings.db_path)

if configured_db_path.is_absolute():
    DB_FILE = configured_db_path
else:
    DB_FILE = PROJECT_ROOT / configured_db_path

DB_FILE = DB_FILE.resolve()

# Создаём папку для БД, если её ещё нет
DB_FILE.parent.mkdir(parents=True, exist_ok=True)

# Создаём подключение SQLite
database_url = URL.create(
    drivername="sqlite",
    database=str(DB_FILE),
)

engine = create_engine(
    database_url,
    connect_args={"check_same_thread": False},
)


# Настройки SQLite
@event.listens_for(engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()

    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")

    cursor.close()


SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)

Base = declarative_base()


def get_db():
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()