"""
Имитатор ESP32-сканеров «ТимКлюч».

Подключается к MQTT-брокеру как настоящие сканеры и шлёт сообщения строго
по контракту (раздел 6 манифеста, docs/mqtt-contract.md). Нужен, чтобы
разрабатывать и показывать систему без оборудования.

Каждый сканер — отдельное MQTT-подключение со своей «последней волей»
(Last Will) offline, как у настоящей платы.

Запуск из папки backend/:

    python tools/simulator.py --scenario move
    python tools/simulator.py --scenario lost --speed 10
    python tools/simulator.py --scenario replay --file observations.csv
    python tools/simulator.py --scenario border --seed 42

Остановка — Ctrl+C: имитатор опубликует offline для всех сканеров.

Адрес брокера и префикс топиков берутся из .env (MQTT_HOST, MQTT_PORT,
MQTT_TOPIC_PREFIX), учётная запись — SIM_MQTT_USERNAME / SIM_MQTT_PASSWORD
(по умолчанию пользователь timkey_sim).
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import paho.mqtt.client as mqtt
from pydantic_settings import BaseSettings, SettingsConfigDict


# =====================================================================
# 1. Настройки
# =====================================================================

# .env лежит в корне репозитория: backend/tools/simulator.py -> ../../.env
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class SimSettings(BaseSettings):
    """Параметры имитатора из .env. Лишние ключи .env игнорируются."""

    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_topic_prefix: str = "timkey"

    # Отдельная учётная запись имитатора: по ACL ей разрешено писать
    # в timkey/scanners/# за любой сканер. Только для разработки.
    sim_mqtt_username: str = "timkey_sim"
    sim_mqtt_password: str = ""

    # Пороги сервера — только чтобы подсказать в консоли, чего ждать.
    status_lost_sec: int = 120
    status_unconfirmed_sec: int = 600

    # utf-8-sig: .env, сохранённый Блокнотом, начинается с BOM.
    model_config = SettingsConfigDict(
        env_file=ENV_FILE, env_file_encoding="utf-8-sig", extra="ignore"
    )


# =====================================================================
# 2. Пилотная раскладка и модель сигнала
# =====================================================================

# Какой сканер в какой зоне стоит. Совпадает с начальными данными пилота
# (tools/init_db.py). Имитатору это нужно только для модели сигнала:
# в сообщения зона не попадает — её сервер берёт из своей таблицы scanners.
SCANNER_ZONES = {
    "scanner_01": "z_storage",
    "scanner_02": "z_corridor",
    "scanner_03": "z_lab",
}

ZONE_TITLES = {
    "z_storage": "вахта",
    "z_corridor": "коридор",
    "z_lab": "лаборатория",
}

BEACONS = ["bcn-1-1", "bcn-1-2", "bcn-1-3"]

# Средний уровень сигнала (дБм): маячок в той же зоне, что и сканер,
# и маячок в чужой зоне.
RSSI_NEAR = -55
RSSI_FAR = -80

# Маячок на границе двух зон: в обеих почти одинаково, в третьей — слабо.
# Разница 1 дБ заведомо меньше гистерезиса (ZONE_HYSTERESIS_DBM = 8).
RSSI_BORDER_A = -67
RSSI_BORDER_B = -68
RSSI_BORDER_OTHER = -85

NOISE_SIGMA = 4.0            # обычный шум, нормальное распределение
OUTLIER_PROBABILITY = 0.03   # доля резких выбросов
OUTLIER_MIN_DB = 15          # величина выброса: от 15 до 20 дБ
OUTLIER_MAX_DB = 20          #   вверх или вниз
SKIP_PROBABILITY = 0.10      # доля пропущенных сообщений (сканер «не услышал»)
PACKETS_MIN = 1              # число пакетов за цикл
PACKETS_MAX = 4

# Тайминги сценариев, секунды «времени сценария» (ускоряются через --speed).
MOVE_ROUTE = ["z_storage", "z_corridor", "z_lab"]
MOVE_STEP_SEC = 60
LOST_AFTER_SEC = 30
SCANNER_DOWN_AFTER_SEC = 30
DEMO_STATIC_SEC = 30
DEMO_MOVE_SEC = MOVE_STEP_SEC * len(MOVE_ROUTE)

# Как часто печатать сводку «сколько отправлено», реальные секунды.
SUMMARY_PERIOD_SEC = 10


@dataclass(frozen=True)
class Placement:
    """Где лежит маячок: какой средний RSSI увидит сканер каждой зоны."""

    label: str                    # человекочитаемое описание для консоли
    base_rssi: dict[str, float]   # zone_id -> средний RSSI


@dataclass(frozen=True)
class World:
    """Состояние «мира» в момент времени сценария."""

    phase: str                             # что сейчас происходит
    beacons: dict[str, Placement | None]   # None — маячок не излучает
    scanners_down: frozenset[str]          # выключенные сканеры


def in_zone(zone_id: str) -> Placement:
    """Маячок лежит в зоне zone_id: её сканер слышит громко, остальные — тихо."""
    base = {z: (RSSI_NEAR if z == zone_id else RSSI_FAR) for z in ZONE_TITLES}
    return Placement(f"{zone_id} ({ZONE_TITLES[zone_id]})", base)


def between(zone_a: str, zone_b: str) -> Placement:
    """Маячок на границе двух зон: в обеих сигнал почти одинаковый."""
    base = {}
    for z in ZONE_TITLES:
        if z == zone_a:
            base[z] = RSSI_BORDER_A
        elif z == zone_b:
            base[z] = RSSI_BORDER_B
        else:
            base[z] = RSSI_BORDER_OTHER
    return Placement(
        f"между {zone_a} и {zone_b} ({ZONE_TITLES[zone_a]} / {ZONE_TITLES[zone_b]})",
        base,
    )


def simulate_rssi(base_rssi: float, rng: random.Random) -> int:
    """
    Одно измерение RSSI: среднее + шум, изредка — резкий выброс.
    Результат обрезается до допустимого контрактом диапазона -127..0.
    """
    value = rng.gauss(base_rssi, NOISE_SIGMA)
    if rng.random() < OUTLIER_PROBABILITY:
        jump = rng.uniform(OUTLIER_MIN_DB, OUTLIER_MAX_DB)
        value += jump if rng.random() < 0.5 else -jump
    return max(-127, min(0, round(value)))


def generate_tick(world: World, rng: random.Random) -> list[tuple[str, str, int, int]]:
    """
    Один цикл сканирования (1 секунда сценария) по всем сканерам.

    Возвращает список (scanner_id, beacon_id, rssi_dbm, packets) —
    по одному на каждую пару «работающий сканер — излучающий маячок»,
    кроме случайно пропущенных.
    """
    result = []
    for scanner_id in sorted(SCANNER_ZONES):
        if scanner_id in world.scanners_down:
            continue
        zone_id = SCANNER_ZONES[scanner_id]
        for beacon_id in sorted(world.beacons):
            placement = world.beacons[beacon_id]
            if placement is None:
                continue
            if rng.random() < SKIP_PROBABILITY:
                continue
            rssi = simulate_rssi(placement.base_rssi[zone_id], rng)
            packets = rng.randint(PACKETS_MIN, PACKETS_MAX)
            result.append((scanner_id, beacon_id, rssi, packets))
    return result


def build_observation(
    scanner_id: str, beacon_id: str, rssi_dbm: int, packets: int, observed_at: str
) -> dict:
    """JSON-наблюдение строго по контракту MQTT."""
    return {
        "scanner_id": scanner_id,
        "beacon_id": beacon_id,
        "observed_at": observed_at,
        "rssi_dbm": rssi_dbm,
        "packets": packets,
    }


def utc_iso_now() -> str:
    """Текущее время UTC в формате контракта: 2026-10-28T09:10:26Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# =====================================================================
# 3. Сценарии
#
# Сценарий — функция «время сценария в секундах -> World».
# Она ничего не отправляет, только описывает, что где лежит:
# так её легко проверить тестами.
# =====================================================================

def all_in_storage() -> dict[str, Placement | None]:
    return {beacon_id: in_zone("z_storage") for beacon_id in BEACONS}


def scenario_static(t: float) -> World:
    return World("все ключи лежат на вахте", all_in_storage(), frozenset())


def scenario_move(t: float) -> World:
    beacons = all_in_storage()
    step = int(t // MOVE_STEP_SEC) % len(MOVE_ROUTE)
    beacons["bcn-1-1"] = in_zone(MOVE_ROUTE[step])
    return World(
        f"ключ bcn-1-1 обходит зоны по {MOVE_STEP_SEC} с, остальные на вахте",
        beacons,
        frozenset(),
    )


def scenario_lost(t: float) -> World:
    beacons = all_in_storage()
    if t >= LOST_AFTER_SEC:
        beacons["bcn-1-2"] = None
        phase = "маячок bcn-1-2 не излучает — ждём смены статуса на сервере"
    else:
        phase = f"все ключи на вахте, через {LOST_AFTER_SEC} с bcn-1-2 пропадёт"
    return World(phase, beacons, frozenset())


def scenario_scanner_down(t: float) -> World:
    if t >= SCANNER_DOWN_AFTER_SEC:
        return World("scanner_02 выключен", all_in_storage(), frozenset({"scanner_02"}))
    return World(
        f"все сканеры работают, через {SCANNER_DOWN_AFTER_SEC} с scanner_02 отключится",
        all_in_storage(),
        frozenset(),
    )


def scenario_border(t: float) -> World:
    beacons = all_in_storage()
    beacons["bcn-1-3"] = between("z_storage", "z_corridor")
    return World(
        "ключ bcn-1-3 на границе вахты и коридора — зона не должна «скакать»",
        beacons,
        frozenset(),
    )


def scenario_demo(t: float) -> World:
    """Для показа: static -> move (один круг) -> lost."""
    if t < DEMO_STATIC_SEC:
        world = scenario_static(t)
        return World(f"этап 1/3, static: {world.phase}", world.beacons, world.scanners_down)

    t -= DEMO_STATIC_SEC
    if t < DEMO_MOVE_SEC:
        world = scenario_move(t)
        return World(f"этап 2/3, move: {world.phase}", world.beacons, world.scanners_down)

    t -= DEMO_MOVE_SEC
    world = scenario_lost(t)
    return World(f"этап 3/3, lost: {world.phase}", world.beacons, world.scanners_down)


SCENARIOS: dict[str, Callable[[float], World]] = {
    "static": scenario_static,
    "move": scenario_move,
    "lost": scenario_lost,
    "scanner_down": scenario_scanner_down,
    "border": scenario_border,
    "demo": scenario_demo,
}


# =====================================================================
# 4. Воспроизведение CSV (сценарий replay)
# =====================================================================

REPLAY_REQUIRED_COLUMNS = ["observed_at", "scanner_id", "beacon_id", "rssi_dbm"]


@dataclass(frozen=True)
class ReplayRow:
    at: datetime
    scanner_id: str
    beacon_id: str
    rssi_dbm: int
    packets: int


def parse_csv_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def load_replay(path: Path) -> list[ReplayRow]:
    """
    Читает CSV, записанный export_observations.py
    (колонки observed_at, scanner_id, zone_id, beacon_id, rssi_dbm, packets).
    Колонка zone_id не нужна: зону сервер берёт из своей таблицы scanners.
    """
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        columns = reader.fieldnames or []
        missing = [c for c in REPLAY_REQUIRED_COLUMNS if c not in columns]
        if missing:
            raise ValueError(f"в файле нет колонок: {', '.join(missing)}")

        rows = []
        # Строка 1 — заголовок, данные начинаются со строки 2.
        for line_number, record in enumerate(reader, start=2):
            try:
                packets_text = (record.get("packets") or "").strip()
                rows.append(
                    ReplayRow(
                        at=parse_csv_time(record["observed_at"]),
                        scanner_id=record["scanner_id"].strip(),
                        beacon_id=record["beacon_id"].strip(),
                        rssi_dbm=int(record["rssi_dbm"]),
                        packets=int(packets_text) if packets_text else 1,
                    )
                )
            except (ValueError, TypeError, AttributeError) as exc:
                raise ValueError(f"строка {line_number}: {exc}") from exc

    rows.sort(key=lambda row: row.at)
    return rows


# =====================================================================
# 5. MQTT-подключение одного сканера
# =====================================================================

def say(message: str, scenario_time: float | None = None) -> None:
    """Печатает строку хода сценария: реальное время и время сценария."""
    stamp = datetime.now().strftime("%H:%M:%S")
    if scenario_time is None:
        print(f"[{stamp}] {message}", flush=True)
    else:
        minutes, seconds = divmod(int(scenario_time), 60)
        print(f"[{stamp}] [+{minutes:02d}:{seconds:02d}] {message}", flush=True)


class ScannerLink:
    """Подключение к брокеру от имени одного сканера, как у настоящей платы."""

    def __init__(self, scanner_id: str, settings: SimSettings, *, weak_wifi: bool = False):
        prefix = settings.mqtt_topic_prefix
        self.scanner_id = scanner_id
        self.observations_topic = f"{prefix}/scanners/{scanner_id}/observations"
        self.status_topic = f"{prefix}/scanners/{scanner_id}/status"
        self.telemetry_topic = f"{prefix}/scanners/{scanner_id}/telemetry"
        self.started_at = time.monotonic()
        self.next_telemetry = self.started_at
        self.ble_packets = 0
        self.wifi_rssi_dbm = -84 if weak_wifi else -55

        self.connected = threading.Event()
        self.stopped = False
        self.last_error: str | None = None
        # Последняя отправленная публикация — чтобы при выключении
        # дождаться, пока хвост очереди действительно уйдёт в сеть.
        self.last_publish: mqtt.MQTTMessageInfo | None = None

        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"timkey_sim_{scanner_id}",
        )
        self.client.username_pw_set(
            settings.sim_mqtt_username, settings.sim_mqtt_password or None
        )
        # Last Will: если имитатор «упадёт», брокер сам объявит сканер offline.
        self.client.will_set(self.status_topic, "offline", qos=1, retain=True)
        self.client.reconnect_delay_set(min_delay=1, max_delay=10)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            self.last_error = str(reason_code)
            return
        if self.stopped:
            return
        # online публикуем при каждом подключении — и после обрыва тоже.
        client.publish(self.status_topic, "online", qos=1, retain=True)
        self.next_telemetry = time.monotonic()
        self.connected.set()
        say(f"{self.scanner_id}: подключён к брокеру, опубликован online")

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        was_connected = self.connected.is_set()
        self.connected.clear()
        if was_connected and not self.stopped:
            say(f"{self.scanner_id}: связь с брокером потеряна ({reason_code}), переподключение...")

    def start(self, host: str, port: int) -> None:
        # Keep-alive 15 с — как в прошивке.
        self.client.connect_async(host, port, keepalive=15)
        self.client.loop_start()

    def publish_observation(self, message: dict) -> bool:
        if self.stopped:
            return False
        self.ble_packets += message["packets"]
        if not self.connected.is_set():
            return False
        info = self.client.publish(
            self.observations_topic, json.dumps(message), qos=0, retain=False
        )
        self.last_publish = info
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def publish_telemetry(self) -> None:
        now = time.monotonic()
        if self.stopped or not self.connected.is_set() or now < self.next_telemetry:
            return
        message = {
            "scanner_id": self.scanner_id, "source": "simulator", "firmware_version": "sim-1.0",
            "uptime_sec": int(now - self.started_at), "wifi_rssi_dbm": self.wifi_rssi_dbm,
            "ble_packets": self.ble_packets, "ble_scanning": True,
        }
        self.last_publish = self.client.publish(
            self.telemetry_topic, json.dumps(message), qos=0, retain=False
        )
        self.next_telemetry = now + 15

    def go_offline(self) -> None:
        """Сканер выключается: публикует offline (retain) и отключается."""
        if self.stopped:
            return
        self.stopped = True
        if self.connected.is_set():
            try:
                # Сначала дожидаемся отправки последних наблюдений, иначе
                # отключение обрежет хвост очереди.
                if self.last_publish is not None:
                    self.last_publish.wait_for_publish(timeout=3)
                info = self.client.publish(self.status_topic, "offline", qos=1, retain=True)
                info.wait_for_publish(timeout=3)
            except (RuntimeError, ValueError):
                pass
        self.client.disconnect()
        self.client.loop_stop()


def connect_scanners(scanner_ids: list[str], settings: SimSettings,
                     weak_wifi: str | None = None) -> dict[str, ScannerLink]:
    """Подключает сканеры и ждёт подключения. Без брокера — понятная ошибка."""
    say(
        f"Брокер {settings.mqtt_host}:{settings.mqtt_port}, "
        f"пользователь {settings.sim_mqtt_username}, сканеры: {', '.join(scanner_ids)}"
    )
    links = {s: ScannerLink(s, settings, weak_wifi=s == weak_wifi) for s in scanner_ids}
    for link in links.values():
        link.start(settings.mqtt_host, settings.mqtt_port)

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if all(link.connected.is_set() for link in links.values()):
            return links
        time.sleep(0.1)

    if any(link.connected.is_set() for link in links.values()):
        say("ВНИМАНИЕ: подключились не все сканеры, остальные будут пытаться дальше")
        return links

    for link in links.values():
        link.stopped = True
        link.client.loop_stop()

    errors = {link.last_error for link in links.values() if link.last_error}
    print()
    print("Не удалось подключиться к MQTT-брокеру.")
    if errors:
        print(f"Брокер ответил: {', '.join(sorted(errors))}")
        print("Проверьте SIM_MQTT_USERNAME / SIM_MQTT_PASSWORD в .env")
        print("и что учётная запись timkey_sim создана (см. mosquitto/README.md).")
    else:
        print("Брокер не отвечает. Проверьте, что Mosquitto запущен,")
        print(f"и MQTT_HOST / MQTT_PORT в .env ({settings.mqtt_host}:{settings.mqtt_port}).")
    sys.exit(1)


# =====================================================================
# 6. Прогон сценариев
# =====================================================================

def sleep_until(target: float, links: dict[str, ScannerLink]) -> None:
    """Диагностика идёт по реальным часам даже в длинных паузах replay."""
    while True:
        for link in links.values():
            link.publish_telemetry()
        delay = target - time.monotonic()
        if delay <= 0:
            return
        time.sleep(min(delay, 1.0))


def report_changes(previous: World | None, current: World, scenario_time: float) -> None:
    """Печатает в консоль всё, что поменялось в «мире» с прошлого шага."""
    if previous is None or previous.phase != current.phase:
        say(f"=== {current.phase} ===", scenario_time)

    for beacon_id in sorted(current.beacons):
        new = current.beacons[beacon_id]
        old = previous.beacons.get(beacon_id) if previous else None
        if previous is not None and (old.label if old else None) == (new.label if new else None):
            continue
        if new is None:
            say(f"Ключ {beacon_id}: маячок перестал излучать", scenario_time)
        elif previous is None or old is None:
            say(f"Ключ {beacon_id}: {new.label}", scenario_time)
        else:
            say(f"Ключ {beacon_id}: {old.label} -> {new.label}", scenario_time)

    gone = current.scanners_down - (previous.scanners_down if previous else frozenset())
    for scanner_id in sorted(gone):
        say(f"Сканер {scanner_id}: публикует offline и замолкает", scenario_time)


def human_duration(seconds: int) -> str:
    """120 -> «2 мин», 30 -> «30 с»."""
    if seconds >= 60 and seconds % 60 == 0:
        return f"{seconds // 60} мин"
    return f"{seconds} с"


def print_expectations(name: str, settings: SimSettings, speed: float) -> None:
    """Подсказка: что должно произойти на сервере и в веб-панели."""
    lost = human_duration(settings.status_lost_sec)
    unconfirmed = human_duration(settings.status_unconfirmed_sec)
    hints = {
        "static": "Все три ключа — «Обнаружен в зоне», зона z_storage.",
        "move": f"Зона ключа bcn-1-1 меняется каждые {MOVE_STEP_SEC} с сценария, "
                "на сервере — с задержкой 15–20 с (окно алгоритма).",
        "lost": f"У bcn-1-2 через {lost} без сигнала — «Временно не обнаруживается», "
                f"через {unconfirmed} — «Местоположение не подтверждено». "
                "Зона остаётся последней известной.",
        "scanner_down": "На странице «Сканеры» scanner_02 становится «не в сети».",
        "border": "У bcn-1-3 статус «Переход / низкая уверенность», зона не прыгает "
                  "между вахтой и коридором.",
        "demo": "Последовательно static, move и lost — для показа.",
        "replay": "Наблюдения из файла уходят с исходными интервалами.",
    }
    say(f"Ожидается: {hints[name]}")
    if speed != 1 and name in ("lost", "demo"):
        say(
            f"Ускорение x{speed:g} ускоряет только сам сценарий. Таймауты сервера "
            "(STATUS_LOST_SEC и др.) идут по реальным часам — для быстрой проверки "
            "уменьшите их в .env и перезапустите сервер."
        )


def run_scenario(
    scenario: Callable[[float], World],
    links: dict[str, ScannerLink],
    speed: float,
    rng: random.Random,
) -> None:
    """
    Главный цикл: каждая секунда сценария — один цикл сканирования.
    При --speed N секунда сценария длится 1/N реальной секунды,
    поэтому и сообщений в реальную секунду становится в N раз больше.
    """
    start = time.monotonic()
    next_summary = start + SUMMARY_PERIOD_SEC
    tick = 0
    previous: World | None = None
    sent = failed = 0

    while True:
        world = scenario(tick)
        report_changes(previous, world, tick)

        # Сканеры, выключившиеся на этом шаге, публикуют offline и замолкают.
        newly_down = world.scanners_down - (previous.scanners_down if previous else frozenset())
        for scanner_id in newly_down:
            links[scanner_id].go_offline()

        observed_at = utc_iso_now()
        for scanner_id, beacon_id, rssi, packets in generate_tick(world, rng):
            message = build_observation(scanner_id, beacon_id, rssi, packets, observed_at)
            if links[scanner_id].publish_observation(message):
                sent += 1
            else:
                failed += 1

        previous = world
        tick += 1

        if time.monotonic() >= next_summary:
            note = f", не отправлено (нет связи): {failed}" if failed else ""
            say(f"отправлено наблюдений: {sent}{note}", tick)
            sent = failed = 0
            next_summary += SUMMARY_PERIOD_SEC

        sleep_until(start + tick / speed, links)


def run_replay(rows: list[ReplayRow], links: dict[str, ScannerLink], speed: float) -> None:
    """Проигрывает записанные наблюдения с исходными интервалами (делёнными на speed)."""
    start = time.monotonic()
    first_at = rows[0].at
    next_summary = start + SUMMARY_PERIOD_SEC
    sent = failed = 0

    for index, row in enumerate(rows, start=1):
        offset = (row.at - first_at).total_seconds()
        sleep_until(start + offset / speed, links)

        # observed_at ставим текущий: старое время сервер всё равно заменил бы
        # своим (проверка MAX_CLOCK_SKEW_SEC).
        message = build_observation(
            row.scanner_id, row.beacon_id, row.rssi_dbm, row.packets, utc_iso_now()
        )
        if links[row.scanner_id].publish_observation(message):
            sent += 1
        else:
            failed += 1

        if time.monotonic() >= next_summary:
            say(f"проиграно {index} из {len(rows)} (отправлено {sent}, не отправлено {failed})", offset)
            next_summary += SUMMARY_PERIOD_SEC

    say(f"Запись проиграна полностью: {len(rows)} наблюдений, не отправлено {failed}")


# =====================================================================
# 7. Командная строка
# =====================================================================

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Имитатор ESP32-сканеров ТимКлюч: шлёт наблюдения по контракту MQTT.",
    )
    parser.add_argument(
        "--scenario",
        required=True,
        choices=[*SCENARIOS, "replay"],
        help="static | move | lost | scanner_down | border | demo | replay",
    )
    parser.add_argument(
        "--speed", type=float, default=1.0,
        help="ускорение времени сценария (по умолчанию 1)",
    )
    parser.add_argument(
        "--file", type=Path,
        help="CSV для сценария replay (из export_observations.py)",
    )
    parser.add_argument(
        "--seed", type=int,
        help="зерно генератора случайных чисел — для воспроизводимого прогона",
    )
    parser.add_argument("--weak-wifi", metavar="SCANNER_ID",
                        help="имитировать слабый Wi-Fi (−84 дБм) на одной плате")
    args = parser.parse_args(argv)

    if args.speed <= 0:
        parser.error("--speed должен быть больше 0")
    if args.scenario == "replay" and args.file is None:
        parser.error("для сценария replay нужен --file")
    if args.scenario == "replay" and not args.file.is_file():
        parser.error(f"файл не найден: {args.file}")
    return args


def main(argv: list[str] | None = None) -> None:
    # Консоль Windows может быть не в UTF-8 — не падаем на редких символах.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    args = parse_args(argv)
    settings = SimSettings()

    if args.file is not None and args.scenario != "replay":
        say("--file используется только в сценарии replay, параметр проигнорирован")

    rows: list[ReplayRow] = []
    if args.scenario == "replay":
        try:
            rows = load_replay(args.file)
        except ValueError as exc:
            print(f"Ошибка в файле {args.file}: {exc}")
            sys.exit(1)
        if not rows:
            print(f"В файле {args.file} нет наблюдений")
            sys.exit(1)
        scanner_ids = sorted({row.scanner_id for row in rows})
        say(f"Загружено наблюдений: {len(rows)}, "
            f"с {rows[0].at:%Y-%m-%d %H:%M:%S} по {rows[-1].at:%H:%M:%S} UTC")
    else:
        scanner_ids = sorted(SCANNER_ZONES)

    say(f"Сценарий: {args.scenario}, ускорение x{args.speed:g}"
        + (f", seed={args.seed}" if args.seed is not None else ""))
    print_expectations(args.scenario, settings, args.speed)

    if args.weak_wifi and args.weak_wifi not in scanner_ids:
        sys.exit(f"Нет сканера {args.weak_wifi} в выбранном сценарии")
    links = connect_scanners(scanner_ids, settings, args.weak_wifi)
    rng = random.Random(args.seed)

    try:
        if args.scenario == "replay":
            run_replay(rows, links, args.speed)
        else:
            run_scenario(SCENARIOS[args.scenario], links, args.speed, rng)
    except KeyboardInterrupt:
        print()
        say("Остановка по Ctrl+C")
    finally:
        for link in links.values():
            link.go_offline()
        say("Все сканеры имитатора отключены (offline)")


if __name__ == "__main__":
    main()
