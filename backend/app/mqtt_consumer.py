
import json
import logging
from datetime import datetime, timedelta

import paho.mqtt.client as mqtt
from pydantic import ValidationError
from sqlalchemy import exists, insert, literal, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal, begin_transaction
from app.models import Scanner, ScannerTelemetry, Key, Observation, SystemEvent
from app.schemas import ObservationMessage, TelemetryMessage
from app.timeutil import parse_iso, to_iso, utc_now


logger = logging.getLogger("timkey.mqtt")


# =========================================================
# 1. Работа со временем
# =========================================================

def parse_observed_at(
    value: str | None,
    received_at: datetime,
) -> str:
    """
    Проверяет время наблюдения из MQTT-сообщения.

    Если время отсутствует, некорректно или слишком сильно
    отличается от времени сервера, используется received_at.
    """

    if not value:
        return to_iso(received_at)

    try:
        parsed = parse_iso(value)

        difference = abs(
            (parsed - received_at).total_seconds()
        )

        if difference > settings.max_clock_skew_sec:
            return to_iso(received_at)

        return to_iso(parsed)

    except (ValueError, TypeError, OverflowError):
        return to_iso(received_at)


# =========================================================
# 2. Запись системных событий
# =========================================================

def add_system_event(
    db: Session,
    event_type: str,
    object_id: str | None,
    payload: dict,
) -> None:
    """Добавляет событие в журнал системы."""

    db.add(
        SystemEvent(
            event_type=event_type,
            object_id=object_id,
            created_at=to_iso(utc_now()),
            payload=json.dumps(
                payload,
                ensure_ascii=False,
            ),
        )
    )


def mark_online(db: Session, scanner: Scanner, received_at: datetime, source: str) -> None:
    scanner.last_seen_at = to_iso(received_at)
    if scanner.status != "online":
        scanner.status = "online"
        add_system_event(db, "scanner_online", scanner.scanner_id, {"source": source})


def process_telemetry(db: Session, topic: str, payload: bytes) -> bool:
    """Проверяем источник до обновления времени контакта и последнего снимка."""
    parts = topic.split("/")
    scanner_id = parts[2] if len(parts) == 4 else None

    def reject(reason: str) -> bool:
        add_system_event(db, "invalid_message", scanner_id, {"topic": topic, "reason": reason})
        db.commit()
        return False

    if (not scanner_id or parts[:2] != [settings.mqtt_topic_prefix, "scanners"]
            or parts[3] != "telemetry"):
        return reject("Unexpected telemetry topic")
    try:
        message = TelemetryMessage.model_validate_json(payload)
    except ValidationError:
        return reject("Invalid telemetry payload")
    if scanner_id != message.scanner_id:
        return reject("Telemetry scanner_id mismatch")

    begin_transaction(db, write=True)
    scanner = db.get(Scanner, scanner_id)
    if scanner is None:
        return reject("Unknown scanner")
    now = utc_now()
    mark_online(db, scanner, now, "telemetry")
    db.merge(ScannerTelemetry(
        **message.model_dump(), received_at=to_iso(now), invalidated=0,
    ))
    db.commit()
    return True


# =========================================================
# 3. Обработка наблюдений от BLE-маячков
# =========================================================

def process_observation(
    db: Session,
    topic: str,
    payload: bytes,
) -> bool:
    """
    Обрабатывает MQTT-наблюдение и сохраняет его в БД.

    Возвращает True, если наблюдение успешно записано.
    Возвращает False, если сообщение отклонено.
    """

    received_at = utc_now()

    # -----------------------------------------------------
    # Шаг 1. Декодирование и проверка JSON
    # -----------------------------------------------------

    try:
        message_text = payload.decode("utf-8")
        data = json.loads(message_text)

        observation = ObservationMessage.model_validate(data)

    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValidationError,
    ) as exc:

        add_system_event(
            db,
            event_type="invalid_message",
            object_id=None,
            payload={
                "topic": topic,
                "reason": str(exc),
                "message": payload[:500].decode(
                    "utf-8",
                    errors="replace",
                ),
            },
        )

        db.commit()

        logger.warning(
            "Некорректное MQTT-сообщение из %s: %s",
            topic,
            exc,
        )

        return False

    # -----------------------------------------------------
    # Шаг 2. Проверка структуры топика
    #
    # Ожидаемый формат:
    # timkey/scanners/{scanner_id}/observations
    # -----------------------------------------------------

    topic_parts = topic.split("/")

    if (
        len(topic_parts) != 4
        or topic_parts[0] != settings.mqtt_topic_prefix
        or topic_parts[1] != "scanners"
        or topic_parts[3] != "observations"
    ):

        add_system_event(
            db,
            event_type="invalid_message",
            object_id=observation.scanner_id,
            payload={
                "topic": topic,
                "reason": "Unexpected topic format",
            },
        )

        db.commit()
        return False

    scanner_id_from_topic = topic_parts[2]

    # -----------------------------------------------------
    # Шаг 3. Проверка совпадения scanner_id
    # -----------------------------------------------------

    if scanner_id_from_topic != observation.scanner_id:

        add_system_event(
            db,
            event_type="invalid_message",
            object_id=observation.scanner_id,
            payload={
                "topic": topic,
                "reason": (
                    "scanner_id in topic "
                    "does not match payload"
                ),
            },
        )

        db.commit()
        return False

    # -----------------------------------------------------
    # Шаг 4. Проверка регистрации сканера
    # -----------------------------------------------------

    begin_transaction(db, write=True)
    scanner = db.get(
        Scanner,
        observation.scanner_id,
    )

    if scanner is None:

        add_system_event(
            db,
            event_type="invalid_message",
            object_id=observation.scanner_id,
            payload={
                "topic": topic,
                "reason": "Unknown scanner",
            },
        )

        db.commit()

        logger.warning(
            "Сообщение от незарегистрированного сканера: %s",
            observation.scanner_id,
        )

        return False

    # -----------------------------------------------------
    # Шаг 5. Проверка регистрации и активности маячка
    # -----------------------------------------------------

    beacon = (
        db.query(Key)
        .filter(Key.beacon_id == observation.beacon_id)
        .first()
    )

    if beacon is None or not beacon.active:

        # Проверяем журнал и пишем одним оператором, в том числе после перезапуска.
        recent = exists().where(
            SystemEvent.object_id == observation.beacon_id,
            SystemEvent.event_type == "unknown_beacon",
            SystemEvent.created_at > to_iso(received_at - timedelta(seconds=60)),
        )
        result = db.execute(insert(SystemEvent).from_select(
            ["event_type", "object_id", "created_at", "payload"],
            select(
                literal("unknown_beacon"), literal(observation.beacon_id),
                literal(to_iso(received_at)),
                literal(json.dumps({"scanner_id": observation.scanner_id}, ensure_ascii=False)),
            ).where(~recent),
        ))
        db.commit()
        if result.rowcount:
            logger.warning("Неизвестный или неактивный маячок: %s", observation.beacon_id)

        return False

    # -----------------------------------------------------
    # Шаг 6. Сохранение наблюдения
    #
    # zone_id берётся из зарегистрированного сканера,
    # а не из MQTT-сообщения.
    # -----------------------------------------------------

    db.add(
        Observation(
            beacon_id=observation.beacon_id,
            scanner_id=scanner.scanner_id,
            zone_id=scanner.zone_id,
            observed_at=parse_observed_at(
                observation.observed_at,
                received_at,
            ),
            received_at=to_iso(received_at),
            rssi_dbm=observation.rssi_dbm,
            packets=observation.packets,
            battery_percent=observation.battery_percent,
        )
    )

    mark_online(db, scanner, received_at, "observation")

    db.commit()

    logger.info(
        "Сохранено наблюдение: "
        "scanner=%s beacon=%s RSSI=%s",
        observation.scanner_id,
        observation.beacon_id,
        observation.rssi_dbm,
    )

    return True


# =========================================================
# 4. Обработка статусов сканеров
# =========================================================

def process_scanner_status(
    db: Session,
    topic: str,
    payload: bytes,
) -> bool:
    """
    Обрабатывает статус сканера: online или offline.

    Ожидаемый топик:
    timkey/scanners/{scanner_id}/status
    """

    topic_parts = topic.split("/")

    # Проверяем структуру топика.
    if (
        len(topic_parts) != 4
        or topic_parts[0] != settings.mqtt_topic_prefix
        or topic_parts[1] != "scanners"
        or topic_parts[3] != "status"
    ):

        add_system_event(
            db,
            event_type="invalid_message",
            object_id=None,
            payload={
                "topic": topic,
                "reason": "Unexpected status topic",
            },
        )

        db.commit()
        return False

    scanner_id = topic_parts[2]

    # Декодируем статус.
    try:
        status = payload.decode("utf-8").strip().lower()

    except UnicodeDecodeError:
        status = ""

    # Разрешены только online и offline.
    if status not in {"online", "offline"}:

        add_system_event(
            db,
            event_type="invalid_message",
            object_id=scanner_id,
            payload={
                "topic": topic,
                "reason": "Status must be online or offline",
            },
        )

        db.commit()
        return False

    # Проверяем регистрацию сканера.
    begin_transaction(db, write=True)
    scanner = db.get(
        Scanner,
        scanner_id,
    )

    if scanner is None:

        add_system_event(
            db,
            event_type="invalid_message",
            object_id=scanner_id,
            payload={
                "topic": topic,
                "reason": "Unknown scanner",
            },
        )

        db.commit()
        return False

    if status == "online":
        mark_online(db, scanner, utc_now(), "status_topic")
    elif scanner.status != "offline":
        previous = scanner.status
        scanner.status = "offline"
        snapshot = db.get(ScannerTelemetry, scanner_id)
        if snapshot:
            snapshot.invalidated = 1
        add_system_event(db, "scanner_offline", scanner_id,
                         {"source": "status_topic", "previous": previous})

    db.commit()

    logger.info(
        "Статус сканера %s: %s",
        scanner_id,
        status,
    )

    return True


# =========================================================
# 5. MQTT Manager
# =========================================================

class MQTTManager:
    """
    Управляет подключением backend к MQTT-брокеру.

    Особенности:
    - MQTT запускается в отдельном потоке.
    - При потере подключения выполняются повторные попытки.
    - Подписки восстанавливаются при каждом подключении.
    - Ошибки отдельных сообщений не останавливают клиент.
    """

    def __init__(self):

        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="timkey_server",
        )

        # Авторизация на MQTT-брокере.
        self.client.username_pw_set(
            settings.mqtt_username,
            settings.mqtt_password,
        )

        # Назначаем обработчики событий.
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.on_disconnect = self._on_disconnect
        self.client.on_connect_fail = self._on_connect_fail

        # Автоматическое увеличение интервала переподключения:
        # 1, 2, 4, 8 ... до 30 секунд.
        self.client.reconnect_delay_set(
            min_delay=1,
            max_delay=30,
        )

    # -----------------------------------------------------
    # Успешное подключение
    # -----------------------------------------------------

    def _on_connect(
        self,
        client,
        userdata,
        flags,
        reason_code,
        properties,
    ):

        if reason_code == 0:

            logger.info(
                "Успешно подключено к MQTT-брокеру!"
            )

            topics = [
                (
                    f"{settings.mqtt_topic_prefix}"
                    "/scanners/+/observations",
                    0,
                ),
                (
                    f"{settings.mqtt_topic_prefix}"
                    "/scanners/+/status",
                    0,
                ),
                (f"{settings.mqtt_topic_prefix}/scanners/+/telemetry", 0),
            ]

            # Подписки выполняются при каждом подключении.
            # Поэтому после восстановления связи они
            # автоматически создаются заново.
            client.subscribe(topics)

            logger.info(
                "Подписки на MQTT-топики оформлены"
            )

        else:

            logger.error(
                "MQTT-брокер отклонил подключение. Код: %s",
                reason_code,
            )

    # -----------------------------------------------------
    # Не удалось установить TCP-соединение
    # -----------------------------------------------------

    def _on_connect_fail(
        self,
        client,
        userdata,
    ):

        logger.warning(
            "Не удалось подключиться к MQTT-брокеру. "
            "Клиент продолжит попытки подключения."
        )

    # -----------------------------------------------------
    # Потеря соединения
    # -----------------------------------------------------

    def _on_disconnect(
        self,
        client,
        userdata,
        disconnect_flags,
        reason_code,
        properties,
    ):

        logger.warning(
            "Соединение с MQTT-брокером потеряно: %s",
            reason_code,
        )

    # -----------------------------------------------------
    # Получение MQTT-сообщения
    # -----------------------------------------------------

    def _on_message(
        self,
        client,
        userdata,
        msg,
    ):

        db = SessionLocal()

        try:

            # Сохранённое брокером online не подтверждает текущую связь.
            if getattr(msg, "retain", False) and (
                msg.topic.endswith("/telemetry") or
                (msg.topic.endswith("/status") and msg.payload.strip().lower() == b"online")
            ):
                return

            if msg.topic.endswith("/telemetry"):
                process_telemetry(db, msg.topic, msg.payload)
            elif msg.topic.endswith("/observations"):

                process_observation(
                    db,
                    msg.topic,
                    msg.payload,
                )

            elif msg.topic.endswith("/status"):

                process_scanner_status(
                    db,
                    msg.topic,
                    msg.payload,
                )

            else:

                logger.warning(
                    "Получено сообщение из неизвестного "
                    "топика: %s",
                    msg.topic,
                )

        except Exception:

            db.rollback()

            logger.exception(
                "Ошибка при обработке MQTT-сообщения "
                "из %s",
                msg.topic,
            )

        finally:

            db.close()

    # -----------------------------------------------------
    # Запуск MQTT-клиента
    # -----------------------------------------------------

    def start(self):

        logger.info(
            "Подключение к MQTT %s:%s...",
            settings.mqtt_host,
            settings.mqtt_port,
        )

        try:

            # Подключаемся асинхронно.
            # Это позволяет FastAPI запускаться даже тогда,
            # когда MQTT-брокер временно недоступен.
            self.client.connect_async(
                settings.mqtt_host,
                settings.mqtt_port,
                60,
            )

            # Запускаем сетевой цикл в отдельном потоке.
            # Paho самостоятельно выполняет переподключение.
            self.client.loop_start()

            logger.info(
                "MQTT-клиент запущен. "
                "Ожидается подключение к брокеру."
            )

        except Exception:

            logger.exception(
                "Не удалось запустить MQTT-клиент."
            )

    # -----------------------------------------------------
    # Остановка MQTT-клиента
    # -----------------------------------------------------

    def stop(self):

        logger.info(
            "Остановка MQTT-клиента..."
        )

        self.client.disconnect()
        self.client.loop_stop()

        logger.info(
            "MQTT-клиент остановлен."
        )


# =========================================================
# 6. Глобальный экземпляр MQTT Manager
# =========================================================

mqtt_manager = MQTTManager()
