
import sys
import os
import asyncio
import logging

# Путь к корню проекта Timkey
sys.path.append(
    os.path.dirname(
        os.path.dirname(
            os.path.abspath(__file__)
        )
    )
)

from contextlib import asynccontextmanager
from fastapi import FastAPI

from app.mqtt_consumer import mqtt_manager
from app.status_worker import status_worker_loop


# =====================================================
# Настройка журналирования
# =====================================================

logging.basicConfig(
    level=logging.INFO,
    format=(
        "%(asctime)s - %(name)s - "
        "%(levelname)s - %(message)s"
    ),
)

logger = logging.getLogger("timkey.main")


# =====================================================
# Жизненный цикл приложения
# =====================================================

@asynccontextmanager
async def lifespan(app: FastAPI):

    logger.info("Запуск сервера ТимКлюч...")

    # Запускаем MQTT-клиент.
    # Если брокер недоступен, FastAPI всё равно работает.
    mqtt_manager.start()

    # Запускаем фоновый пересчёт статусов.
    worker_task = asyncio.create_task(
        status_worker_loop(),
        name="timkey-status-worker",
    )

    logger.info("Фоновый пересчёт статусов запущен")

    try:
        yield

    finally:
        logger.info("Остановка сервера ТимКлюч...")

        # Останавливаем фоновую задачу.
        worker_task.cancel()

        try:
            await worker_task
        except asyncio.CancelledError:
            logger.info("Фоновый пересчёт остановлен")

        # Останавливаем MQTT.
        mqtt_manager.stop()

        logger.info("Сервер ТимКлюч остановлен")


# =====================================================
# Создание FastAPI
# =====================================================

app = FastAPI(
    title="ТимКлюч API",
    version="1.0",
    lifespan=lifespan,
)


# =====================================================
# Проверка доступности сервера
# =====================================================

@app.get("/api/health")
def health_check():

    return {
        "status": "ok",
        "db": "ok",
        "message": "Сервер ТимКлюч работает!",
    }
