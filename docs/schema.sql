-- ТимКлюч: схема базы данных (SQLite 3)
-- Версия схемы 2. Время хранится в UTC в формате ISO 8601.

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- Контрольные зоны пилота
CREATE TABLE zones (
    zone_id      TEXT PRIMARY KEY,                 -- например, 'z_storage'
    title        TEXT NOT NULL,                    -- 'Зона хранения ключей (вахта)'
    floor        INTEGER,                          -- этаж
    description  TEXT,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- Стационарные ESP32-сканеры; связь «сканер — зона» хранится только здесь
CREATE TABLE scanners (
    scanner_id   TEXT PRIMARY KEY,                 -- 'scanner_01'
    title        TEXT NOT NULL,
    zone_id      TEXT NOT NULL REFERENCES zones(zone_id) ON UPDATE CASCADE,
    status       TEXT NOT NULL DEFAULT 'unknown'
                 CHECK (status IN ('online','offline','unknown')),
    last_seen_at TEXT,                             -- время последнего сообщения
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- Последнее измерение от каждой платы
CREATE TABLE scanner_telemetry (
    scanner_id       TEXT PRIMARY KEY REFERENCES scanners(scanner_id) ON DELETE CASCADE,
    received_at      TEXT NOT NULL,
    source           TEXT NOT NULL CHECK (source IN ('esp32','simulator')),
    firmware_version TEXT NOT NULL,
    uptime_sec       INTEGER NOT NULL CHECK (uptime_sec >= 0),
    wifi_rssi_dbm    INTEGER NOT NULL CHECK (wifi_rssi_dbm BETWEEN -127 AND 0),
    ble_packets      INTEGER NOT NULL CHECK (ble_packets >= 0),
    ble_scanning     INTEGER NOT NULL CHECK (ble_scanning IN (0,1)),
    invalidated      INTEGER NOT NULL DEFAULT 0 CHECK (invalidated IN (0,1))
);

-- Карточки контролируемых связок ключей
CREATE TABLE keys (
    key_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL,                    -- 'Ключи от ауд. 204'
    beacon_id    TEXT NOT NULL UNIQUE,             -- 'bcn-1-1' = iBeacon Major-Minor
    active       INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    note         TEXT,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- Неизменяемая история принятых BLE-наблюдений
CREATE TABLE observations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    beacon_id       TEXT NOT NULL REFERENCES keys(beacon_id) ON UPDATE CASCADE,
    scanner_id      TEXT NOT NULL REFERENCES scanners(scanner_id),
    -- зона сканера на момент приёма
    zone_id         TEXT NOT NULL REFERENCES zones(zone_id),
    observed_at     TEXT NOT NULL,      -- конец цикла сканирования
    received_at     TEXT NOT NULL,      -- время приёма сервером
    -- максимальный RSSI и число пакетов за цикл сканирования
    rssi_dbm        INTEGER NOT NULL CHECK (rssi_dbm BETWEEN -127 AND 20),
    packets         INTEGER NOT NULL DEFAULT 1 CHECK (packets >= 1),
    battery_percent INTEGER CHECK (battery_percent BETWEEN 0 AND 100)
);
CREATE INDEX ix_obs_beacon_time ON observations (beacon_id, observed_at);
CREATE INDEX ix_obs_scanner_time ON observations (scanner_id, observed_at);

-- Текущее агрегированное состояние каждого ключа (одна строка на ключ)
CREATE TABLE key_status (
    key_id          INTEGER PRIMARY KEY REFERENCES keys(key_id) ON DELETE CASCADE,
    -- последняя подтверждённая зона
    current_zone_id TEXT REFERENCES zones(zone_id),
    status          TEXT NOT NULL DEFAULT 'no_data'
                    CHECK (status IN ('in_zone','low_confidence','temporarily_lost',
                                      'unconfirmed','no_data','inactive')),
    last_seen_at    TEXT,
    confidence      REAL CHECK (confidence BETWEEN 0 AND 1),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    -- учитывать только наблюдения с id больше этого значения после включения
    observation_floor_id INTEGER NOT NULL DEFAULT 0
);

-- Технические события: смена зоны/статуса, потеря связи, ошибки сообщений
CREATE TABLE system_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type  TEXT NOT NULL CHECK (event_type IN (
                    'zone_changed','status_changed','scanner_online',
                    'scanner_offline','invalid_message','unknown_beacon')),
    object_id   TEXT,                              -- key_id или scanner_id
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    payload     TEXT                               -- подробности в JSON
);
CREATE INDEX ix_events_object_time ON system_events (object_id, created_at);

PRAGMA user_version = 2;
