import os
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Вычисляем абсолютный путь к корню проекта (папка Timkey)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ENV_FILE_PATH = os.path.join(BASE_DIR, ".env")

class Settings(BaseSettings):
    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_username: str
    mqtt_password: str
    mqtt_topic_prefix: str = "timkey"

    db_path: str = "backend/timkey.db"
    log_dir: str = "logs"

    api_host: str = "0.0.0.0"
    api_port: int = 8000

    zone_window_sec: int = 15
    zone_min_observations: int = 3
    zone_hysteresis_dbm: int = 8
    status_lost_sec: int = 120
    status_unconfirmed_sec: int = 600
    status_recalc_period_sec: int = 5
    scanner_offline_sec: int = 60
    scanner_telemetry_stale_sec: int = Field(default=45, ge=1)
    scanner_weak_wifi_dbm: int = Field(default=-75, ge=-127, le=0)
    max_clock_skew_sec: int = 5

    # Указываем точный путь к .env
    model_config = SettingsConfigDict(env_file=ENV_FILE_PATH, env_file_encoding="utf-8", extra="ignore")

settings = Settings()
