from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ZoneShort(APIModel):
    zone_id: str
    title: str


class HealthResponse(APIModel):
    status: str = Field(examples=["ok"])
    mqtt_connected: bool = Field(examples=[True])
    db: str = Field(examples=["ok"])
    server_time: str = Field(examples=["2026-10-28T09:10:30Z"])


class KeyCreate(APIModel):
    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Название не может быть пустым")
        return value

    title: str = Field(min_length=1, max_length=200, examples=["Ключи 2"])
    beacon_id: str = Field(
        pattern=r"^bcn-\d+-\d+$",
        max_length=64,
        examples=["bcn-1-2"],
        description="Идентификатор BLE-маячка: bcn-Major-Minor",
    )
    note: str | None = Field(default=None, max_length=1000)


class KeyUpdate(APIModel):
    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("Название не может быть пустым")
        return value

    title: str | None = Field(default=None, min_length=1, max_length=200)
    beacon_id: str | None = Field(default=None, pattern=r"^bcn-\d+-\d+$", max_length=64)
    active: bool | None = None
    note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def reject_null_for_required_updates(self):
        for field_name in ("title", "beacon_id", "active"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Поле '{field_name}' не может быть null")
        return self


class KeyRead(APIModel):
    key_id: int
    title: str
    beacon_id: str
    active: bool
    note: str | None = None
    status: str
    zone: ZoneShort | None = None
    last_seen_at: str | None = None
    confidence: float | None = None
    battery_percent: int | None = None
    updated_at: str | None = None


class ZoneCreate(APIModel):
    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Название не может быть пустым")
        return value

    zone_id: str = Field(min_length=1, max_length=64, examples=["z_lab"])
    title: str = Field(min_length=1, max_length=200, examples=["Лаборатория"])
    floor: int | None = None
    description: str | None = Field(default=None, max_length=1000)


class ZoneUpdate(APIModel):
    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("Название не может быть пустым")
        return value

    title: str | None = Field(default=None, min_length=1, max_length=200)
    floor: int | None = None
    description: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def require_at_least_one_field(self):
        if not self.model_fields_set:
            raise ValueError("Необходимо передать хотя бы одно поле для изменения")
        if "title" in self.model_fields_set and self.title is None:
            raise ValueError("Поле 'title' не может быть null")
        return self


class ZoneRead(APIModel):
    zone_id: str
    title: str
    floor: int | None = None
    description: str | None = None
    created_at: str
    scanners_count: int
    keys_count: int


class ScannerCreate(APIModel):
    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Название не может быть пустым")
        return value

    scanner_id: str = Field(min_length=1, max_length=64, examples=["scanner_03"])
    title: str = Field(min_length=1, max_length=200, examples=["Сканер 3 (лаборатория)"])
    zone_id: str = Field(min_length=1, max_length=64, examples=["z_lab"])


class ScannerUpdate(APIModel):
    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("Название не может быть пустым")
        return value

    title: str | None = Field(default=None, min_length=1, max_length=200)
    zone_id: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def require_at_least_one_field(self):
        if not self.model_fields_set:
            raise ValueError("Необходимо передать хотя бы одно поле для изменения")
        for field_name in ("title", "zone_id"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Поле '{field_name}' не может быть null")
        return self


class ScannerSnapshot(APIModel):
    received_at: str
    source: str
    firmware_version: str
    uptime_sec: int
    wifi_rssi_dbm: int
    ble_packets: int
    ble_scanning: bool
    stale: bool


class ScannerOutages(APIModel):
    hours: int
    disconnects: int
    downtime_sec: int
    longest_sec: int
    last_disconnect_at: str | None
    last_source: str | None


class ScannerRead(APIModel):
    scanner_id: str
    title: str
    zone: ZoneShort
    status: str
    last_seen_at: str | None = None
    telemetry: ScannerSnapshot | None = None
    outages: ScannerOutages | None = None
    alerts: list[str] = Field(default_factory=list)


class ObservationRead(APIModel):
    observed_at: str
    scanner_id: str
    zone_id: str
    rssi_dbm: int
    packets: int


class ZoneChange(APIModel):
    at: str
    from_zone_id: str | None = None
    to_zone_id: str | None = None


class StatusChange(APIModel):
    at: str
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class KeyTransitions(APIModel):
    key_id: int
    initial_zone_id: str | None = None
    initial_status: str | None = None
    zone_changes: list[ZoneChange]
    status_changes: list[StatusChange]


class KeyHistory(KeyTransitions):
    from_: str = Field(alias="from")
    to: str
    observations: list[ObservationRead]
    observations_truncated: bool

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class SignalSummary(APIModel):
    scanner_id: str
    scanner_title: str
    observations: int
    packets: int
    min_dbm: int
    max_dbm: int
    mean_dbm: float
    stddev_dbm: float | None


class KeyAnalytics(KeyTransitions):
    title: str
    beacon_id: str
    signals: list[SignalSummary]


class AnalyticsReport(APIModel):
    from_: str = Field(alias="from")
    to: str
    keys: list[KeyAnalytics]


class EventRead(APIModel):
    id: int
    event_type: str
    object_id: str | None = None
    created_at: str
    payload: Any = None


class MissingKey(APIModel):
    key_id: int
    title: str
    status: str
    last_zone: ZoneShort | None = None
    last_seen_at: str | None = None
    minutes_missing: int | None = None


class MissingReport(APIModel):
    minutes: int
    generated_at: str
    keys: list[MissingKey]
