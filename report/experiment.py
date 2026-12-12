"""Приложение к отчёту. Запуск из корня проекта: python report/experiment.py."""

import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from random import Random
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.zone_engine import (
    ObservationSample,
    PreviousZoneState,
    ZoneEngineConfig,
    calculate_zone,
)
from tools.simulator import SCANNER_ZONES, generate_tick, scenario_lost, scenario_move, scenario_static


START = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)
SEEDS = range(1, 51)
PERIOD = 5
CONFIG = ZoneEngineConfig()
ROUTE = [(60, "z_corridor"), (120, "z_lab"), (180, "z_storage")]


def decisions(scenario, beacon_id, seed, seconds):
    """Решения алгоритма в модельном времени, без сетевой задержки."""
    rng = Random(seed)
    samples = []
    previous = None
    last_seen = None
    for second in range(seconds):
        now = START + timedelta(seconds=second)
        # Генерируем все пары сканер–маячок до отбора нужной связки.
        for scanner, beacon, rssi, _ in generate_tick(scenario(second), rng):
            if beacon == beacon_id:
                samples.append(ObservationSample(SCANNER_ZONES[scanner], rssi, now))
                last_seen = now

        # Распределяем переносы по пяти возможным фазам пересчёта.
        if second % PERIOD != seed % PERIOD:
            continue
        result = calculate_zone(samples, previous, now, last_seen, CONFIG)
        previous = PreviousZoneState(result.current_zone_id, result.status, result.confidence)
        yield second, result


def main():
    delays = []
    missed = 0
    wrong_static = 0
    unconfirmed_static = 0
    for seed in SEEDS:
        stationary = list(decisions(scenario_static, "bcn-1-1", seed, 240))
        confirmed = [d for _, d in stationary if d.status == "in_zone"]
        if not confirmed:
            unconfirmed_static += 1
        if any(d.current_zone_id != "z_storage" for d in confirmed):
            wrong_static += 1

        moving = list(decisions(scenario_move, "bcn-1-1", seed, 240))
        for start, target in ROUTE:
            first = next(
                (t for t, d in moving if start <= t < start + 60
                 and d.status == "in_zone" and d.current_zone_id == target),
                None,
            )
            if first is None:
                missed += 1
            else:
                delays.append(first - start)

    print(f"Статика, прогонов: {len(SEEDS)}. С ошибкой зоны: {wrong_static}. "
          f"Без подтверждения: {unconfirmed_static}.")
    print(f"Переходы, подтверждено: {len(delays)}. Пропущено: {missed}.")
    if delays:
        print(f"Задержка, с: мин. {min(delays)}, медиана {median(delays):g}, макс. {max(delays)}.")
        print("Задержка (с) и число переходов:", sorted(Counter(delays).items()))

    print("Потеря сигнала второй связки, seed=42")
    previous = None
    for second, decision in decisions(scenario_lost, "bcn-1-2", 42, 640):
        if decision.status != previous:
            last_seen = decision.last_seen_at
            last = (last_seen - START).total_seconds() if last_seen else None
            print(f"{second} с: {decision.status}, последнее наблюдение (с): {last}")
            previous = decision.status


if __name__ == "__main__":
    main()
