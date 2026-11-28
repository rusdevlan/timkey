
from datetime import datetime, timedelta, timezone

import pytest

from app.zone_engine import (
    ObservationSample,
    PreviousZoneState,
    ZoneEngineConfig,
    calculate_zone,
)


# Фиксированное время, чтобы тесты всегда давали
# одинаковый результат независимо от времени запуска.
NOW = datetime(
    2026, 11, 28, 12, 0, 0,
    tzinfo=timezone.utc,
)


@pytest.fixture
def config():
    return ZoneEngineConfig(
        window_sec=15,
        min_observations=3,
        hysteresis_dbm=8,
        lost_sec=120,
        unconfirmed_sec=600,
    )


def make_samples(zone_id, values, seconds_ago=1):
    """Создаёт тестовые наблюдения одной зоны."""

    return [
        ObservationSample(
            zone_id=zone_id,
            rssi_dbm=value,
            observed_at=NOW - timedelta(
                seconds=seconds_ago + index
            ),
        )
        for index, value in enumerate(values)
    ]


def last_seen(seconds_ago=1):
    return NOW - timedelta(seconds=seconds_ago)


# =========================================================
# 1. Стабильное нахождение в одной зоне
# =========================================================

def test_key_stably_in_one_zone(config):
    observations = make_samples(
        "z_storage",
        [-60, -61, -59, -62],
    )

    result = calculate_zone(
        observations=observations,
        previous_state=PreviousZoneState(
            current_zone_id=None,
            status="no_data",
        ),
        now=NOW,
        last_seen_at=last_seen(),
        config=config,
    )

    assert result.current_zone_id == "z_storage"
    assert result.status == "in_zone"
    assert result.confidence == 1.0


# =========================================================
# 2. Победа зоны с более сильным сигналом
# =========================================================

def test_stronger_zone_wins_when_margin_is_sufficient(config):
    observations = (
        make_samples("z_storage", [-70, -71, -69])
        + make_samples("z_lab", [-55, -56, -54])
    )

    result = calculate_zone(
        observations=observations,
        previous_state=PreviousZoneState(
            current_zone_id="z_storage",
            status="in_zone",
        ),
        now=NOW,
        last_seen_at=last_seen(),
        config=config,
    )

    assert result.current_zone_id == "z_lab"
    assert result.status == "in_zone"
    assert result.confidence == pytest.approx(15 / 16)


# =========================================================
# 3. Переход из зоны A в зону B
# =========================================================

def test_transition_requires_sufficient_signal_advantage(config):
    # Сначала зона B сильнее всего на 5 дБм.
    # Это меньше порога 8 дБм.
    first_observations = (
        make_samples("z_storage", [-60, -61, -59])
        + make_samples("z_lab", [-55, -56, -54])
    )

    first_result = calculate_zone(
        observations=first_observations,
        previous_state=PreviousZoneState(
            current_zone_id="z_storage",
            status="in_zone",
        ),
        now=NOW,
        last_seen_at=last_seen(),
        config=config,
    )

    assert first_result.current_zone_id == "z_storage"
    assert first_result.status == "low_confidence"

    # Затем сигнал зоны B становится значительно сильнее.
    second_observations = (
        make_samples("z_storage", [-65, -64, -66])
        + make_samples("z_lab", [-50, -49, -51])
    )

    second_result = calculate_zone(
        observations=second_observations,
        previous_state=PreviousZoneState(
            current_zone_id=first_result.current_zone_id,
            status=first_result.status,
            confidence=first_result.confidence,
        ),
        now=NOW,
        last_seen_at=last_seen(),
        config=config,
    )

    assert second_result.current_zone_id == "z_lab"
    assert second_result.status == "in_zone"


# =========================================================
# 4. Дребезг на границе двух зон
# =========================================================

def test_borderline_signal_does_not_change_zone(config):
    observations = (
        make_samples("z_storage", [-60, -61, -59])
        + make_samples("z_corridor", [-56, -55, -57])
    )

    result = calculate_zone(
        observations=observations,
        previous_state=PreviousZoneState(
            current_zone_id="z_storage",
            status="in_zone",
        ),
        now=NOW,
        last_seen_at=last_seen(),
        config=config,
    )

    assert result.current_zone_id == "z_storage"
    assert result.status == "low_confidence"
    assert result.confidence < 1.0


# =========================================================
# 5. Медиана RSSI и отбрасывание одиночных выбросов
# =========================================================

def test_median_and_min_observations_ignore_outliers(config):
    observations = (
        # Основная зона: медиана равна -60.
        make_samples("z_storage", [-60, -60, -60, -100])

        # Вторая зона сильнее на 5 дБм, но недостаточно
        # для переключения с учётом гистерезиса.
        + make_samples("z_lab", [-55, -55, -55])

        # Очень сильный одиночный выброс.
        # Одна запись не удовлетворяет N_min = 3.
        + make_samples("z_corridor", [-5])
    )

    result = calculate_zone(
        observations=observations,
        previous_state=PreviousZoneState(
            current_zone_id="z_storage",
            status="in_zone",
        ),
        now=NOW,
        last_seen_at=last_seen(),
        config=config,
    )

    assert result.current_zone_id == "z_storage"
    assert result.status == "low_confidence"
    assert result.confidence == pytest.approx(5 / 16)


# =========================================================
# 6. Недостаточно наблюдений для подтверждения зоны
# =========================================================

def test_fewer_than_min_observations_do_not_confirm_zone(config):
    observations = make_samples(
        "z_lab",
        [-50, -51],
    )

    result = calculate_zone(
        observations=observations,
        previous_state=PreviousZoneState(
            current_zone_id="z_storage",
            status="temporarily_lost",
        ),
        now=NOW,
        last_seen_at=last_seen(),
        config=config,
    )

    assert result.current_zone_id == "z_storage"
    assert result.status == "low_confidence"
    assert result.confidence == 0.0


# =========================================================
# 7. Потеря сигнала более чем на 2 минуты
# =========================================================

def test_key_becomes_temporarily_lost(config):
    result = calculate_zone(
        observations=[],
        previous_state=PreviousZoneState(
            current_zone_id="z_storage",
            status="in_zone",
            confidence=0.9,
        ),
        now=NOW,
        last_seen_at=last_seen(121),
        config=config,
    )

    assert result.current_zone_id == "z_storage"
    assert result.status == "temporarily_lost"
    assert result.confidence == 0.0


# =========================================================
# 8. Потеря подтверждения более чем на 10 минут
# =========================================================

def test_key_becomes_unconfirmed(config):
    result = calculate_zone(
        observations=[],
        previous_state=PreviousZoneState(
            current_zone_id="z_storage",
            status="temporarily_lost",
        ),
        now=NOW,
        last_seen_at=last_seen(601),
        config=config,
    )

    assert result.current_zone_id == "z_storage"
    assert result.status == "unconfirmed"
    assert result.confidence == 0.0


# =========================================================
# 9. Ключ никогда не наблюдался
# =========================================================

def test_key_without_observations_has_no_data(config):
    result = calculate_zone(
        observations=[],
        previous_state=None,
        now=NOW,
        last_seen_at=None,
        config=config,
    )

    assert result.current_zone_id is None
    assert result.status == "no_data"
    assert result.confidence is None
    assert result.last_seen_at is None


# =========================================================
# 10. Возврат ключа после временной потери
# =========================================================

def test_key_returns_after_temporary_loss(config):
    observations = make_samples(
        "z_lab",
        [-55, -56, -54],
    )

    result = calculate_zone(
        observations=observations,
        previous_state=PreviousZoneState(
            current_zone_id="z_storage",
            status="temporarily_lost",
        ),
        now=NOW,
        last_seen_at=last_seen(),
        config=config,
    )

    assert result.current_zone_id == "z_lab"
    assert result.status == "in_zone"
    assert result.confidence == 1.0


# =========================================================
# 11. Старые наблюдения не учитываются
# =========================================================

def test_observations_outside_window_are_ignored(config):
    observations = make_samples(
        "z_lab",
        [-50, -51, -49],
        seconds_ago=30,
    )

    result = calculate_zone(
        observations=observations,
        previous_state=PreviousZoneState(
            current_zone_id="z_storage",
            status="in_zone",
            confidence=0.9,
        ),
        now=NOW,
        last_seen_at=last_seen(),
        config=config,
    )

    assert result.current_zone_id == "z_storage"
    assert result.status == "in_zone"
    assert result.confidence == 0.0


# =========================================================
# 12. Проверка некорректных параметров
# =========================================================

def test_invalid_config_is_rejected():
    with pytest.raises(ValueError):
        ZoneEngineConfig(
            window_sec=0,
        )

    with pytest.raises(ValueError):
        ZoneEngineConfig(
            min_observations=0,
        )

    with pytest.raises(ValueError):
        ZoneEngineConfig(
            lost_sec=600,
            unconfirmed_sec=120,
        )
