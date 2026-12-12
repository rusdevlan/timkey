from pydantic import BaseModel, ConfigDict, Field
from typing import Literal, Optional


class TelemetryMessage(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True)

    scanner_id: str = Field(min_length=1, max_length=64)
    source: Literal["esp32", "simulator"] = "esp32"
    firmware_version: str = Field(min_length=1, max_length=64)
    uptime_sec: int = Field(ge=0, le=2**63 - 1)
    wifi_rssi_dbm: int = Field(ge=-127, le=0)
    ble_packets: int = Field(ge=0, le=2**63 - 1)
    ble_scanning: bool


class ObservationMessage(BaseModel):
    """
    Схема входящего MQTT-сообщения от ESP32.
    Строго по контракту из docs/mqtt-contract.md
    """
    scanner_id: str = Field(..., description="ID сканера")
    beacon_id: str = Field(..., description="ID маячка в формате bcn-Major-Minor")
    rssi_dbm: int = Field(..., ge=-127, le=20, description="Уровень сигнала")
    observed_at: Optional[str] = Field(None, description="Время наблюдения (UTC ISO 8601)")
    packets: int = Field(1, ge=1, description="Количество пакетов за цикл")
    battery_percent: Optional[int] = Field(None, ge=0, le=100, description="Заряд батареи")
    zone_id: Optional[str] = Field(None, description="Игнорируется сервером")
