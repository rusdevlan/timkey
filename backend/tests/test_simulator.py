"""
Тесты имитатора ESP32 (tools/simulator.py).

Брокер не нужен: проверяются сценарии, модель сигнала, формат сообщений
и то, как сгенерированные данные обрабатывает настоящий алгоритм зоны.
"""

import os
import random
import re
import sys
from unittest.mock import Mock
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

import pytest

# Значения нужны только для загрузки настроек приложения при импорте.
os.environ.setdefault("MQTT_USERNAME", "test_user")
os.environ.setdefault("MQTT_PASSWORD", "test_password")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import simulator as sim  # noqa: E402

from app.schemas import ObservationMessage, TelemetryMessage  # noqa: E402
from app.zone_engine import (  # noqa: E402
    ObservationSample,
    PreviousZoneState,
    ZoneEngineConfig,
    calculate_zone,
)


BASE_TIME = datetime(2026, 10, 28, 9, 0, 0, tzinfo=timezone.utc)


def run_offline(scenario, seconds, seed=1):
    """Прогоняет сценарий без брокера: [(t, scanner_id, beacon_id, rssi, packets)]."""
    rng = random.Random(seed)
    result = []
    for t in range(seconds):
        for item in sim.generate_tick(scenario(t), rng):
            result.append((t, *item))
    return result


def track_zone(records, beacon_id, seconds, previous=None, start=0):
    """
    Пропускает наблюдения одного маячка через zone_engine так, как это делает
    status_worker: раз в секунду, с окном и временем последнего наблюдения.
    Возвращает список решений по секундам, начиная с секунды start.
    """
    config = ZoneEngineConfig()
    samples = [
        (t, ObservationSample(sim.SCANNER_ZONES[scanner], rssi, BASE_TIME + timedelta(seconds=t)))
        for t, scanner, beacon, rssi, _ in records
        if beacon == beacon_id
    ]
    decisions = []
    for now_t in range(start, seconds):
        visible = [s for t, s in samples if now_t - config.window_sec <= t <= now_t]
        seen = [t for t, _ in samples if t <= now_t]
        last_seen = BASE_TIME + timedelta(seconds=max(seen)) if seen else None
        decision = calculate_zone(
            visible, previous, BASE_TIME + timedelta(seconds=now_t), last_seen, config
        )
        previous = PreviousZoneState(decision.current_zone_id, decision.status, decision.confidence)
        decisions.append(decision)
    return decisions


# =========================================================
# 1. Контракт сообщений
# =========================================================

@pytest.mark.parametrize("name", sorted(sim.SCENARIOS))
def test_messages_match_contract(name):
    """Каждое сообщение любого сценария проходит схему сервера."""
    records = run_offline(sim.SCENARIOS[name], 60)
    assert records

    for _, scanner_id, beacon_id, rssi, packets in records:
        message = sim.build_observation(scanner_id, beacon_id, rssi, packets, sim.utc_iso_now())
        parsed = ObservationMessage.model_validate(message)

        assert parsed.scanner_id in sim.SCANNER_ZONES
        assert re.fullmatch(r"bcn-\d+-\d+", parsed.beacon_id)
        assert -127 <= parsed.rssi_dbm <= 0
        assert 1 <= parsed.packets <= 4
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", parsed.observed_at)
        assert "zone_id" not in message


def test_topics_follow_contract():
    settings = sim.SimSettings(mqtt_topic_prefix="timkey")
    link = sim.ScannerLink("scanner_03", settings)

    assert link.observations_topic == "timkey/scanners/scanner_03/observations"
    assert link.status_topic == "timkey/scanners/scanner_03/status"
    assert link.telemetry_topic == "timkey/scanners/scanner_03/telemetry"


def test_telemetry_during_replay_gap_until_shutdown(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(sim.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(sim.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    link = sim.ScannerLink("scanner_02", sim.SimSettings(), weak_wifi=True)
    link.client = Mock()
    link.connected.set()
    link.publish_observation({"packets": 3})
    sim.sleep_until(31, {"scanner_02": link})
    link.go_offline()
    sim.sleep_until(60, {"scanner_02": link})
    calls = [c for c in link.client.publish.call_args_list if c.args[0] == link.telemetry_topic]
    assert all(c.kwargs == {"retain": False, "qos": 0} for c in calls)
    messages = [TelemetryMessage.model_validate_json(c.args[1]) for c in calls]
    assert [m.uptime_sec for m in messages] == [0, 15, 30]
    assert all(m.source == "simulator" and m.ble_packets == 3 and m.wifi_rssi_dbm == -84 for m in messages)
    assert link.client.publish.call_args.args == (link.status_topic, "offline")


# =========================================================
# 2. Модель сигнала
# =========================================================

def test_signal_model_near_and_far():
    """Сканер своей зоны слышит маячок около -55 дБм, чужие — около -80."""
    records = run_offline(sim.scenario_static, 300)

    near = [r for _, s, _, r, _ in records if sim.SCANNER_ZONES[s] == "z_storage"]
    far = [r for _, s, _, r, _ in records if sim.SCANNER_ZONES[s] != "z_storage"]

    assert abs(median(near) - sim.RSSI_NEAR) <= 1
    assert abs(median(far) - sim.RSSI_FAR) <= 1


def test_about_ten_percent_messages_skipped():
    ticks = 2000
    records = run_offline(sim.scenario_static, ticks)
    expected = ticks * len(sim.SCANNER_ZONES) * len(sim.BEACONS)

    assert 0.88 <= len(records) / expected <= 0.92


def test_outliers_are_rare():
    rng = random.Random(7)
    values = [sim.simulate_rssi(-55, rng) for _ in range(20000)]
    # Шум σ=4 почти никогда не уводит дальше 13 дБ; дальше — выбросы.
    share = sum(abs(v + 55) > 13 for v in values) / len(values)

    assert 0.015 <= share <= 0.045


def test_same_seed_gives_same_run():
    assert run_offline(sim.scenario_move, 100, seed=42) == run_offline(sim.scenario_move, 100, seed=42)
    assert run_offline(sim.scenario_move, 100, seed=42) != run_offline(sim.scenario_move, 100, seed=43)


# =========================================================
# 3. Сценарии
# =========================================================

def zone_of(world, beacon_id):
    placement = world.beacons[beacon_id]
    if placement is None:
        return None
    return max(placement.base_rssi, key=placement.base_rssi.get)


def test_static_all_in_storage():
    world = sim.scenario_static(500)
    assert all(zone_of(world, b) == "z_storage" for b in sim.BEACONS)
    assert not world.scanners_down


def test_move_route_and_timing():
    assert zone_of(sim.scenario_move(0), "bcn-1-1") == "z_storage"
    assert zone_of(sim.scenario_move(59), "bcn-1-1") == "z_storage"
    assert zone_of(sim.scenario_move(60), "bcn-1-1") == "z_corridor"
    assert zone_of(sim.scenario_move(120), "bcn-1-1") == "z_lab"
    assert zone_of(sim.scenario_move(180), "bcn-1-1") == "z_storage"  # по кругу
    # Остальные ключи не двигаются.
    assert zone_of(sim.scenario_move(130), "bcn-1-2") == "z_storage"


def test_lost_beacon_stops_after_30_seconds():
    rng = random.Random(1)
    before = sim.generate_tick(sim.scenario_lost(29), rng)
    after = [sim.generate_tick(sim.scenario_lost(30 + i), rng) for i in range(20)]

    assert any(beacon == "bcn-1-2" for _, beacon, _, _ in before)
    assert all(beacon != "bcn-1-2" for tick in after for _, beacon, _, _ in tick)


def test_scanner_down_goes_silent_after_30_seconds():
    assert "scanner_02" not in sim.scenario_scanner_down(29).scanners_down
    assert "scanner_02" in sim.scenario_scanner_down(30).scanners_down

    records = run_offline(sim.scenario_scanner_down, 60)
    assert any(s == "scanner_02" for t, s, *_ in records if t < 30)
    assert all(s != "scanner_02" for t, s, *_ in records if t >= 30)


def test_demo_runs_static_move_lost():
    move_start = sim.DEMO_STATIC_SEC
    lost_start = sim.DEMO_STATIC_SEC + sim.DEMO_MOVE_SEC

    assert "static" in sim.scenario_demo(0).phase
    assert "move" in sim.scenario_demo(move_start).phase
    assert zone_of(sim.scenario_demo(move_start + 60), "bcn-1-1") == "z_corridor"
    assert zone_of(sim.scenario_demo(move_start + 120), "bcn-1-1") == "z_lab"
    assert "lost" in sim.scenario_demo(lost_start).phase
    assert sim.scenario_demo(lost_start + sim.LOST_AFTER_SEC).beacons["bcn-1-2"] is None


# =========================================================
# 4. Сценарии глазами настоящего алгоритма зоны
# =========================================================

def test_move_detected_by_zone_engine_within_20_seconds():
    """Проверка этапа 7 манифеста: смена зоны видна не позже чем через 15–20 с."""
    seconds = 200
    decisions = track_zone(run_offline(sim.scenario_move, seconds), "bcn-1-1", seconds)

    for step, zone in [(60, "z_corridor"), (120, "z_lab"), (180, "z_storage")]:
        switched = next(t for t in range(step, seconds) if decisions[t].current_zone_id == zone)
        assert switched - step <= 20, f"{zone}: переход замечен через {switched - step} с"

    # До первого перехода ключ уверенно на вахте.
    assert all(d.current_zone_id == "z_storage" for d in decisions[10:60])


def test_static_keys_stay_in_zone():
    seconds = 120
    records = run_offline(sim.scenario_static, seconds)
    for beacon_id in sim.BEACONS:
        decisions = track_zone(records, beacon_id, seconds)
        assert all(d.current_zone_id == "z_storage" and d.status == "in_zone" for d in decisions[5:])


@pytest.mark.parametrize("seed", range(1, 11))
def test_border_key_does_not_jump(seed):
    """
    Гистерезис: на границе зона не скачет, появляется low_confidence.

    Проверяем установившийся режим — когда окно уже заполнено. В первые
    секунды, пока в окне всего ZONE_MIN_OBSERVATIONS наблюдений, медиана
    из трёх значений неустойчива и ложная смена зоны возможна: это свойство
    алгоритма и порога N_min, а не имитатора.
    """
    seconds = 300
    window = ZoneEngineConfig().window_sec
    previous = PreviousZoneState("z_storage", "in_zone", 1.0)
    records = run_offline(sim.scenario_border, seconds, seed)
    decisions = track_zone(records, "bcn-1-3", seconds, previous, start=window + 1)

    assert all(d.current_zone_id == "z_storage" for d in decisions)
    assert any(d.status == "low_confidence" for d in decisions)


# =========================================================
# 5. Воспроизведение CSV
# =========================================================

def test_load_replay_sorts_and_defaults(tmp_path):
    path = tmp_path / "obs.csv"
    path.write_text(
        "\ufeffobserved_at,scanner_id,zone_id,beacon_id,rssi_dbm,packets\n"
        "2026-10-28T09:10:02Z,scanner_02,z_corridor,bcn-1-1,-70,2\n"
        "2026-10-28T09:10:00Z,scanner_01,z_storage,bcn-1-1,-55,\n",
        encoding="utf-8",
    )
    rows = sim.load_replay(path)

    assert [r.scanner_id for r in rows] == ["scanner_01", "scanner_02"]
    assert rows[0].packets == 1
    assert (rows[1].at - rows[0].at).total_seconds() == 2


def test_load_replay_reports_problems(tmp_path):
    no_column = tmp_path / "a.csv"
    no_column.write_text("observed_at,scanner_id,beacon_id\n", encoding="utf-8")
    with pytest.raises(ValueError, match="rssi_dbm"):
        sim.load_replay(no_column)

    bad_value = tmp_path / "b.csv"
    bad_value.write_text(
        "observed_at,scanner_id,beacon_id,rssi_dbm\n2026-10-28T09:10:00Z,scanner_01,bcn-1-1,громко\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="строка 2"):
        sim.load_replay(bad_value)


# =========================================================
# 6. Аргументы командной строки
# =========================================================

def test_args_validation(tmp_path):
    assert sim.parse_args(["--scenario", "move", "--speed", "5", "--seed", "3"]).speed == 5

    for bad in (
        ["--scenario", "replay"],
        ["--scenario", "replay", "--file", str(tmp_path / "missing.csv")],
        ["--scenario", "move", "--speed", "0"],
        ["--scenario", "unknown"],
    ):
        with pytest.raises(SystemExit):
            sim.parse_args(bad)
