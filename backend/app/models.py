from sqlalchemy import CheckConstraint, Column, Float, ForeignKey, Index, Integer, String, text

from .db import Base

UTC_NOW = text("(strftime('%Y-%m-%dT%H:%M:%SZ','now'))")


class Zone(Base):
    __tablename__ = "zones"
    zone_id = Column(String, primary_key=True)
    title = Column(String, nullable=False)
    floor = Column(Integer)
    description = Column(String)
    created_at = Column(String, nullable=False, server_default=UTC_NOW)


class Scanner(Base):
    __tablename__ = "scanners"
    __table_args__ = (CheckConstraint("status IN ('online','offline','unknown')"),)
    scanner_id = Column(String, primary_key=True)
    title = Column(String, nullable=False)
    zone_id = Column(String, ForeignKey("zones.zone_id", onupdate="CASCADE"), nullable=False)
    status = Column(String, nullable=False, default="unknown", server_default="unknown")
    last_seen_at = Column(String)
    created_at = Column(String, nullable=False, server_default=UTC_NOW)


class ScannerTelemetry(Base):
    """Последний снимок диагностики, одна строка на плату."""
    __tablename__ = "scanner_telemetry"
    __table_args__ = (
        CheckConstraint("source IN ('esp32','simulator')"),
        CheckConstraint("uptime_sec >= 0 AND ble_packets >= 0"),
        CheckConstraint("wifi_rssi_dbm BETWEEN -127 AND 0"),
        CheckConstraint("ble_scanning IN (0,1) AND invalidated IN (0,1)"),
    )
    scanner_id = Column(String, ForeignKey("scanners.scanner_id", ondelete="CASCADE"), primary_key=True)
    received_at = Column(String, nullable=False)
    source = Column(String, nullable=False)
    firmware_version = Column(String, nullable=False)
    uptime_sec = Column(Integer, nullable=False)
    wifi_rssi_dbm = Column(Integer, nullable=False)
    ble_packets = Column(Integer, nullable=False)
    ble_scanning = Column(Integer, nullable=False)
    invalidated = Column(Integer, nullable=False, server_default=text("0"))


class Key(Base):
    __tablename__ = "keys"
    __table_args__ = (CheckConstraint("active IN (0,1)"), {"sqlite_autoincrement": True})
    key_id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String, nullable=False)
    beacon_id = Column(String, unique=True, nullable=False)
    active = Column(Integer, nullable=False, default=1, server_default=text("1"))
    note = Column(String)
    created_at = Column(String, nullable=False, server_default=UTC_NOW)


class Observation(Base):
    __tablename__ = "observations"
    __table_args__ = (
        CheckConstraint("rssi_dbm BETWEEN -127 AND 20"),
        CheckConstraint("packets >= 1"),
        CheckConstraint("battery_percent BETWEEN 0 AND 100"),
        Index("ix_obs_beacon_time", "beacon_id", "observed_at"),
        Index("ix_obs_scanner_time", "scanner_id", "observed_at"),
        {"sqlite_autoincrement": True},
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    beacon_id = Column(String, ForeignKey("keys.beacon_id", onupdate="CASCADE"), nullable=False)
    scanner_id = Column(String, ForeignKey("scanners.scanner_id"), nullable=False)
    zone_id = Column(String, ForeignKey("zones.zone_id"), nullable=False)
    observed_at = Column(String, nullable=False)
    received_at = Column(String, nullable=False)
    rssi_dbm = Column(Integer, nullable=False)
    packets = Column(Integer, nullable=False, default=1, server_default=text("1"))
    battery_percent = Column(Integer)


class KeyStatus(Base):
    __tablename__ = "key_status"
    __table_args__ = (
        CheckConstraint("status IN ('in_zone','low_confidence','temporarily_lost',"
                        "'unconfirmed','no_data','inactive')"),
        CheckConstraint("confidence BETWEEN 0 AND 1"),
    )
    key_id = Column(Integer, ForeignKey("keys.key_id", ondelete="CASCADE"), primary_key=True)
    current_zone_id = Column(String, ForeignKey("zones.zone_id"))
    status = Column(String, nullable=False, default="no_data", server_default="no_data")
    last_seen_at = Column(String)
    confidence = Column(Float)
    updated_at = Column(String, nullable=False, server_default=UTC_NOW)
    # Идентификатор последнего наблюдения до повторного включения ключа.
    observation_floor_id = Column(Integer, nullable=False, server_default=text("0"))


class SystemEvent(Base):
    __tablename__ = "system_events"
    __table_args__ = (
        CheckConstraint("event_type IN ('zone_changed','status_changed','scanner_online',"
                        "'scanner_offline','invalid_message','unknown_beacon')"),
        Index("ix_events_object_time", "object_id", "created_at"),
        {"sqlite_autoincrement": True},
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    event_type = Column(String, nullable=False)
    object_id = Column(String)
    created_at = Column(String, nullable=False, server_default=UTC_NOW)
    payload = Column(String)
