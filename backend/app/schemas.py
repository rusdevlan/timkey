from pydantic import BaseModel, Field
from typing import Optional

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
