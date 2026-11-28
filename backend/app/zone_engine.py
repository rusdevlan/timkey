
"""
Алгоритм определения зоны нахождения ключа.

Модуль не обращается к БД, MQTT, сети или системным часам.
Все входные данные, текущее время и параметры передаются снаружи.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Iterable


# =========================================================
# 1. Структуры входных и выходных данных
# =========================================================

@dataclass(frozen=True)
class ObservationSample:
    """Одно наблюдение маячка конкретным сканером."""

    zone_id: str
    rssi_dbm: int
    observed_at: datetime | str


@dataclass(frozen=True)
class PreviousZoneState:
    """Предыдущее известное состояние ключа."""

    current_zone_id: str | None
    status: str
    confidence: float | None = None


@dataclass(frozen=True)
class ZoneEngineConfig:
    """Настройки алгоритма, получаемые из конфигурации проекта."""

    window_sec: int = 15
    min_observations: int = 3
    hysteresis_dbm: int = 8
    lost_sec: int = 120
    unconfirmed_sec: int = 600

    def __post_init__(self):
        if self.window_sec <= 0:
            raise ValueError("window_sec должен быть больше 0")

        if self.min_observations < 1:
            raise ValueError("min_observations должен быть не меньше 1")

        if self.hysteresis_dbm <= 0:
            raise ValueError("hysteresis_dbm должен быть больше 0")

        if self.lost_sec < 0:
            raise ValueError("lost_sec не может быть отрицательным")

        if self.unconfirmed_sec <= self.lost_sec:
            raise ValueError(
                "unconfirmed_sec должен быть больше lost_sec"
            )


@dataclass(frozen=True)
class ZoneDecision:
    """Результат вычисления нового состояния ключа."""

    current_zone_id: str | None
    status: str
    confidence: float | None
    last_seen_at: datetime | None


# =========================================================
# 2. Нормализация времени
# =========================================================

def _to_utc(value: datetime | str) -> datetime:
    """
    Приводит дату к UTC.

    Поддерживает:
    - datetime с часовым поясом;
    - datetime без часового пояса (считаем его UTC);
    - ISO 8601, включая окончание Z.
    """

    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise ValueError(
                f"Некорректное время: {value}"
            ) from exc

    if not isinstance(value, datetime):
        raise TypeError(
            "Время должно иметь тип datetime или str"
        )

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


# =========================================================
# 3. Основная функция алгоритма
# =========================================================

def calculate_zone(
    observations: Iterable[ObservationSample],
    previous_state: PreviousZoneState | None,
    now: datetime,
    last_seen_at: datetime | str | None,
    config: ZoneEngineConfig,
) -> ZoneDecision:
    """
    Определяет текущую зону и статус ключа.

    observations:
        Наблюдения одного маячка. Фактически в расчёт
        попадут только данные из временного окна.

    previous_state:
        Предыдущая зона, статус и уверенность.
        Может отсутствовать.

    now:
        Текущее время, переданное вызывающей стороной.

    last_seen_at:
        Время самого свежего наблюдения за всё время.
        Передаётся отдельно, чтобы определить потерю сигнала.

    config:
        Параметры алгоритма.
    """

    now = _to_utc(now)

    # Если предыдущего состояния нет, используем начальное.
    if previous_state is None:
        previous_zone = None
        previous_status = "no_data"
    else:
        previous_zone = previous_state.current_zone_id
        previous_status = previous_state.status

    # -----------------------------------------------------
    # Шаг 1–2. Проверяем, было ли хотя бы одно наблюдение.
    # -----------------------------------------------------

    if last_seen_at is None:
        return ZoneDecision(
            current_zone_id=None,
            status="no_data",
            confidence=None,
            last_seen_at=None,
        )

    last_seen = _to_utc(last_seen_at)

    # Сколько времени прошло с последнего наблюдения.
    seconds_since_seen = (now - last_seen).total_seconds()

    # -----------------------------------------------------
    # Шаг 3. Если прошло больше 10 минут:
    # местоположение больше не подтверждается.
    # -----------------------------------------------------

    if seconds_since_seen > config.unconfirmed_sec:
        return ZoneDecision(
            current_zone_id=previous_zone,
            status="unconfirmed",
            confidence=0.0,
            last_seen_at=last_seen,
        )

    # -----------------------------------------------------
    # Шаг 4. Если прошло больше 2 минут:
    # ключ временно потерян.
    # -----------------------------------------------------

    if seconds_since_seen > config.lost_sec:
        return ZoneDecision(
            current_zone_id=previous_zone,
            status="temporarily_lost",
            confidence=0.0,
            last_seen_at=last_seen,
        )

    # -----------------------------------------------------
    # Шаг 5. Выбираем наблюдения за временное окно.
    # Интервал: [now - window_sec, now].
    # -----------------------------------------------------

    window_start = now - timedelta(
        seconds=config.window_sec
    )

    observations_by_zone: dict[str, list[int]] = {}

    for observation in observations:
        observed_at = _to_utc(observation.observed_at)

        # Не учитываем старые и будущие наблюдения.
        if not (window_start <= observed_at <= now):
            continue

        observations_by_zone.setdefault(
            observation.zone_id,
            [],
        ).append(observation.rssi_dbm)

    # -----------------------------------------------------
    # Шаг 6. Рассчитываем медиану и количество наблюдений
    # отдельно для каждой зоны.
    # -----------------------------------------------------

    zone_statistics = []

    for zone_id, rssi_values in observations_by_zone.items():
        zone_median = median(rssi_values)
        observation_count = len(rssi_values)

        # Отбрасываем зоны с недостаточным числом данных.
        if observation_count < config.min_observations:
            continue

        zone_statistics.append(
            (zone_id, zone_median, observation_count)
        )

    # -----------------------------------------------------
    # Шаг 7. Если подходящих зон нет,
    # сохраняем прежнее состояние.
    # -----------------------------------------------------

    if not zone_statistics:
        new_status = previous_status

        if previous_status in {
            "no_data",
            "temporarily_lost",
            "unconfirmed",
        }:
            new_status = "low_confidence"

        return ZoneDecision(
            current_zone_id=previous_zone,
            status=new_status,
            confidence=0.0,
            last_seen_at=last_seen,
        )

    # -----------------------------------------------------
    # Шаг 8. Сортируем зоны по медиане RSSI.
    # Чем значение ближе к нулю, тем сигнал сильнее.
    # При равенстве используем zone_id для стабильного
    # и воспроизводимого результата.
    # -----------------------------------------------------

    zone_statistics.sort(
        key=lambda item: (-item[1], item[0])
    )

    best_zone, best_median, _ = zone_statistics[0]

    # -----------------------------------------------------
    # Шаг 9. Рассчитываем отрыв и уверенность.
    # Если зона только одна, отрыв бесконечный.
    # -----------------------------------------------------

    if len(zone_statistics) == 1:
        margin = float("inf")
        confidence = 1.0
    else:
        second_median = zone_statistics[1][1]
        margin = best_median - second_median

        confidence = min(
            1.0,
            margin / (2 * config.hysteresis_dbm),
        )

    # -----------------------------------------------------
    # Шаг 10. Если отрыв достиг порога гистерезиса,
    # принимаем новую наиболее сильную зону.
    # -----------------------------------------------------

    if margin >= config.hysteresis_dbm:
        return ZoneDecision(
            current_zone_id=best_zone,
            status="in_zone",
            confidence=confidence,
            last_seen_at=last_seen,
        )

    # -----------------------------------------------------
    # Шаг 11. Отрыв меньше порога.
    # Если лучшая зона совпадает с прежней,
    # сохраняем статус in_zone.
    # -----------------------------------------------------

    if best_zone == previous_zone:
        return ZoneDecision(
            current_zone_id=previous_zone,
            status="in_zone",
            confidence=confidence,
            last_seen_at=last_seen,
        )

    # Если лучшая зона другая, не переключаемся.
    # Ждём более уверенного сигнала.
    return ZoneDecision(
        current_zone_id=previous_zone,
        status="low_confidence",
        confidence=confidence,
        last_seen_at=last_seen,
    )
