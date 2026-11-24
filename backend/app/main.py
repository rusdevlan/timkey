import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from contextlib import asynccontextmanager
from fastapi import FastAPI
import logging

from app.config import settings
from app.mqtt_consumer import mqtt_manager

# Настраиваем логирование, чтобы видеть сообщения в консоли
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("timkey.main")

# Управление жизненным циклом (запуск/остановка MQTT)
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Этот код выполняется при запуске сервера
    logger.info("Запуск сервера ТимКлюч...")
    mqtt_manager.start()

    yield # Здесь сервер работает

    # Этот код выполняется при выключении сервера
    logger.info("Остановка сервера ТимКлюч...")
    mqtt_manager.stop()

# Создаем приложение
app = FastAPI(
    title="ТимКлюч API",
    version="1.0",
    lifespan=lifespan
)

@app.get("/api/health")
def health_check():
    return {
        "status": "ok",
        "db": "ok",
        "message": "Сервер ТимКлюч работает!"
    }