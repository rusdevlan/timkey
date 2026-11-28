
"""
Фоновый пересчёт статусов ключей и сканеров.

Каждые STATUS_RECALC_PERIOD_SEC секунд:
1. Выбирает активные ключи.
2. Получает последние наблюдения и время последнего обнаружения.
3. Вызывает алгоритм определения зоны.
4. Обновляет key_status.
5. Записывает изменения в system_events.
6. Проверяет, не потеряна ли связь со сканерами.
"""

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.models import (
    Key,
    KeyStatus,
    Observation,
    Scanner,
    SystemEvent,
)
from app.zone_engine import (
    ObservationSample,
    PreviousZoneState,
    ZoneEngineConfig,
    calculate_zone,
)


logger = logging.getLogger("timkey.status_worker")


# =========================================================
# 1. Работа со временем
# =========================================================

def utc_now() -> datetime:
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


def to_utc(value: datetime | str) -> datetime:
    """Приводит datetime или ISO-строку к UTC."""

    if isinstance(value, str):
        value = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def to_iso(value: datetime) -> str:
    """Преобразует время в единый формат UTC."""
    return value.astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


# =========================================================
# 2. Запись системных событий
# =========================================================

def add_system_event(
    db: Session,
    event_type: str,
    object_id: str,
    payload: dict,
    now: datetime,
) -> None:
    """Добавляет событие в системный журнал."""

    db.add(
        SystemEvent(
            event_type=event_type,
            object_id=str(object_id),
            created_at=to_iso(now),
            payload=json.dumps(
                payload,
                ensure_ascii=False,
            ),
        )
    )


# =========================================================
# 3. Настройки алгоритма
# =========================================================

def get_zone_config() -> ZoneEngineConfig:
    """Формирует настройки алгоритма из .env."""

    return ZoneEngineConfig(
        window_sec=settings.zone_window_sec,
        min_observations=settings.zone_min_observations,
        hysteresis_dbm=settings.zone_hysteresis_dbm,
        lost_sec=settings.status_lost_sec,
        unconfirmed_sec=settings.status_unconfirmed_sec,
    )


# =========================================================
# 4. Пересчёт состояния ключей
# =========================================================

def update_key_statuses(
    db: Session,
    now: datetime,
) -> dict:
    """
    Пересчитывает состояние каждого активного ключа.

    Функция принимает готовую SQLAlchemy-сессию и время.
    Поэтому её можно отдельно проверять автоматическими тестами.
    """

    now = to_utc(now)
    now_iso = to_iso(now)

    config = get_zone_config()

    window_start = now - timedelta(
        seconds=config.window_sec
    )
    window_start_iso = to_iso(window_start)

    active_keys = (
        db.query(Key)
        .filter(Key.active == 1)
        .order_by(Key.key_id)
        .all()
    )

    zones_changed = 0
    statuses_changed = 0

    for key in active_keys:

        # ---------------------------------------------
        # Находим последнюю запись статуса ключа.
        # ---------------------------------------------

        status_row = db.get(
            KeyStatus,
            key.key_id,
        )

        if status_row is None:
            # Если записи ещё нет, создаём начальное состояние.
            status_row = KeyStatus(
                key_id=key.key_id,
                current_zone_id=None,
                status="no_data",
                last_seen_at=None,
                confidence=None,
                updated_at=now_iso,
            )

            db.add(status_row)
            db.flush()

            previous_zone = None
            previous_status = "no_data"

        else:
            previous_zone = status_row.current_zone_id
            previous_status = status_row.status

        previous_state = PreviousZoneState(
            current_zone_id=previous_zone,
            status=previous_status,
            confidence=status_row.confidence,
        )

        # ---------------------------------------------
        # Получаем последнее наблюдение за всё время.
        # Оно необходимо для проверки таймаутов.
        # ---------------------------------------------

        latest_observation = (
            db.query(Observation)
            .filter(
                Observation.beacon_id == key.beacon_id
            )
            .order_by(
                Observation.observed_at.desc(),
                Observation.id.desc(),
            )
            .first()
        )

        if latest_observation is None:
            last_seen_at = None
        else:
            last_seen_at = latest_observation.observed_at

        # ---------------------------------------------
        # Получаем наблюдения за последние W секунд.
        # ---------------------------------------------

        recent_observations = (
            db.query(Observation)
            .filter(
                Observation.beacon_id == key.beacon_id,
                Observation.observed_at >= window_start_iso,
                Observation.observed_at <= now_iso,
            )
            .order_by(
                Observation.observed_at.asc(),
                Observation.id.asc(),
            )
            .all()
        )

        samples = [
            ObservationSample(
                zone_id=item.zone_id,
                rssi_dbm=item.rssi_dbm,
                observed_at=item.observed_at,
            )
            for item in recent_observations
        ]

        # ---------------------------------------------
        # Рассчитываем новое состояние ключа.
        # ---------------------------------------------

        decision = calculate_zone(
            observations=samples,
            previous_state=previous_state,
            now=now,
            last_seen_at=last_seen_at,
            config=config,
        )

        new_zone = decision.current_zone_id
        new_status = decision.status

        # ---------------------------------------------
        # Фиксируем смену зоны.
        # ---------------------------------------------

        if previous_zone != new_zone:
            add_system_event(
                db=db,
                event_type="zone_changed",
                object_id=str(key.key_id),
                payload={
                    "from": previous_zone,
                    "to": new_zone,
                },
                now=now,
            )

            zones_changed += 1

        # ---------------------------------------------
        # Фиксируем смену статуса.
        # ---------------------------------------------

        if previous_status != new_status:
            add_system_event(
                db=db,
                event_type="status_changed",
                object_id=str(key.key_id),
                payload={
                    "from": previous_status,
                    "to": new_status,
                },
                now=now,
            )

            statuses_changed += 1

        # ---------------------------------------------
        # Сохраняем результат в key_status.
        # ---------------------------------------------

        status_row.current_zone_id = new_zone
        status_row.status = new_status
        status_row.last_seen_at = (
            to_iso(decision.last_seen_at)
            if decision.last_seen_at is not None
            else None
        )
        status_row.confidence = decision.confidence
        status_row.updated_at = now_iso

    return {
        "keys_processed": len(active_keys),
        "zones_changed": zones_changed,
        "statuses_changed": statuses_changed,
    }


# =========================================================
# 5. Контроль состояния сканеров
# =========================================================

def update_scanner_statuses(
    db: Session,
    now: datetime,
) -> int:
    """
    Переводит зависшие сканеры из online в offline,
    если давно не поступали сообщения.
    """

    now = to_utc(now)

    offline_threshold = settings.scanner_offline_sec
    offline_count = 0

    scanners = (
        db.query(Scanner)
        .filter(Scanner.status == "online")
        .all()
    )

    for scanner in scanners:

        # Без времени последнего сообщения нельзя
        # достоверно рассчитать таймаут.
        if scanner.last_seen_at is None:
            continue

        last_seen = to_utc(scanner.last_seen_at)

        seconds_since_seen = (
            now - last_seen
        ).total_seconds()

        if seconds_since_seen > offline_threshold:

            scanner.status = "offline"

            add_system_event(
                db=db,
                event_type="scanner_offline",
                object_id=scanner.scanner_id,
                payload={
                    "source": "timeout",
                    "last_seen_at": scanner.last_seen_at,
                },
                now=now,
            )

            offline_count += 1

            logger.warning(
                "Сканер %s отмечен как offline: "
                "нет сообщений %.0f секунд",
                scanner.scanner_id,
                seconds_since_seen,
            )

    return offline_count


# =========================================================
# 6. Одна полная итерация пересчёта
# =========================================================

def process_status_iteration(
    db: Session,
    now: datetime,
) -> dict:
    """
    Выполняет один полный пересчёт ключей и сканеров.

    Предназначена также для прямого вызова из pytest.
    """

    now = to_utc(now)

    key_stats = update_key_statuses(
        db=db,
        now=now,
    )

    offline_scanners = update_scanner_statuses(
        db=db,
        now=now,
    )

    db.commit()

    return {
        **key_stats,
        "scanners_offline": offline_scanners,
    }


# =========================================================
# 7. Постоянная фоновая задача
# =========================================================

async def status_worker_loop():
    """
    Запускает пересчёт по расписанию.

    Каждая итерация использует собственную сессию БД.
    Ошибка одной итерации не завершает весь цикл.
    """

    period = max(
        1,
        settings.status_recalc_period_sec,
    )

    logger.info(
        "Фоновый пересчёт статусов запущен. "
        "Период: %s сек.",
        period,
    )

    while True:

        db = SessionLocal()

        try:
            stats = process_status_iteration(
                db=db,
                now=utc_now(),
            )

            if (
                stats["zones_changed"]
                or stats["statuses_changed"]
                or stats["scanners_offline"]
            ):
                logger.info(
                    "Пересчёт: %s",
                    stats,
                )

        except Exception:
            db.rollback()

            logger.exception(
                "Ошибка фонового пересчёта. "
                "Следующая итерация будет продолжена."
            )

        finally:
            db.close()

        await asyncio.sleep(period)
