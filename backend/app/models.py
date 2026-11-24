from sqlalchemy import Column, Integer, String, Float, ForeignKey
from .db import Base

class Zone(Base):
    __tablename__ = "zones"
    zone_id = Column(String, primary_key=True)
    title = Column(String, nullable=False)
    floor = Column(Integer)
    description = Column(String)
    created_at = Column(String, nullable=False)

class Scanner(Base):
    __tablename__ = "scanners"
    scanner_id = Column(String, primary_key=True)
    title = Column(String, nullable=False)
    zone_id = Column(String, ForeignKey("zones.zone_id"), nullable=False)
    status = Column(String, nullable=False, default="unknown")
    last_seen_at = Column(String)
    created_at = Column(String, nullable=False)

class Key(Base):
    __tablename__ = "keys"
    key_id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String, nullable=False)
    beacon_id = Column(String, unique=True, nullable=False)
    active = Column(Integer, nullable=False, default=1)
    note = Column(String)
    created_at = Column(String, nullable=False)

class Observation(Base):
    __tablename__ = "observations"
    id = Column(Integer, primary_key=True, autoincrement=True)
    beacon_id = Column(String, ForeignKey("keys.beacon_id"), nullable=False)
    scanner_id = Column(String, ForeignKey("scanners.scanner_id"), nullable=False)
    zone_id = Column(String, ForeignKey("zones.zone_id"), nullable=False)
    observed_at = Column(String, nullable=False)
    received_at = Column(String, nullable=False)
    rssi_dbm = Column(Integer, nullable=False)
    packets = Column(Integer, nullable=False, default=1)
    battery_percent = Column(Integer)

class KeyStatus(Base):
    __tablename__ = "key_status"
    key_id = Column(Integer, ForeignKey("keys.key_id"), primary_key=True)
    current_zone_id = Column(String, ForeignKey("zones.zone_id"))
    status = Column(String, nullable=False, default="no_data")
    last_seen_at = Column(String)
    confidence = Column(Float)
    updated_at = Column(String, nullable=False)

class SystemEvent(Base):
    __tablename__ = "system_events"
    id = Column(Integer, primary_key=True, autoincrement=True)
    event_type = Column(String, nullable=False)
    object_id = Column(String)
    created_at = Column(String, nullable=False)
    payload = Column(String)