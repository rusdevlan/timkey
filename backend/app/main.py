from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager, contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

# Позволяет запускать приложение как `uvicorn app.main:app` из backend/.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api import events, keys, reports, scanners, zones
from app.api.schemas import HealthResponse
from app.config import settings
from app.db import SessionLocal, engine
from app.mqtt_consumer import mqtt_manager
from app.schema import require_current_schema
from app.status_worker import status_worker_loop

LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
logger = logging.getLogger("timkey.main")


@contextmanager
def file_logging(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(directory / "timkey.log", maxBytes=5 * 1024 * 1024,
                                  backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    app_logger = logging.getLogger("timkey")
    level = app_logger.level
    app_logger.setLevel(logging.INFO)
    app_logger.addHandler(handler)
    try:
        yield
    finally:
        app_logger.removeHandler(handler)
        app_logger.setLevel(level)
        handler.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    require_current_schema(engine)
    with file_logging(PROJECT_ROOT / settings.log_dir):
        logger.info("Запуск сервера ТимКлюч...")
        mqtt_manager.start()
        worker_task = asyncio.create_task(status_worker_loop(), name="timkey-status-worker")
        try:
            yield
        finally:
            logger.info("Остановка сервера ТимКлюч...")
            worker_task.cancel()
            try:
                await worker_task
            except asyncio.CancelledError:
                pass
            finally:
                mqtt_manager.stop()


app = FastAPI(
    title="ТимКлюч API",
    version="1.0.0",
    description="REST API системы мониторинга местоположения ключей ТимКлюч",
    lifespan=lifespan,
)

app.include_router(keys.router)
app.include_router(zones.router)
app.include_router(scanners.router)
app.include_router(events.router)
app.include_router(reports.router)


@app.get("/api/health", response_model=HealthResponse, tags=["Система"], summary="Состояние сервера")
def health_check():
    db_ok = False
    db = SessionLocal()
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        logger.exception("Проверка подключения к БД не прошла")
    finally:
        db.close()

    mqtt_client = getattr(mqtt_manager, "client", None)
    try:
        mqtt_connected = bool(mqtt_client and mqtt_client.is_connected())
    except Exception:
        mqtt_connected = False

    from app.api.utils import api_timestamp, utc_now
    return {
        "status": "ok" if db_ok else "degraded",
        "mqtt_connected": mqtt_connected,
        "db": "ok" if db_ok else "error",
        "server_time": api_timestamp(utc_now()),
    }


# Если frontend/ уже присутствует в корне репозитория, раздаём его через тот же origin.
FRONTEND_DIR = PROJECT_ROOT / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
