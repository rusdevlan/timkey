import json
import logging
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.models import Scanner, Key, Observation, SystemEvent
from app.schemas import ObservationMessage

logger = logging.getLogger("timkey.mqtt")


def utc_now() -> datetime:
    """Текущее время в UTC."""
    return datetime.now(timezone.utc)


def to_iso(value: datetime) -> str:
    """Время в формате UTC: YYYY-MM-DDTHH:MM:SSZ."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_observed_at(value: str | None, received_at: datetime) -> str:
    """
    Проверяет время из сообщения.
    Если его нет, оно некорректно или слишком далеко от серверного,
    используем время получения сообщения сервером.
    """
    if not value:
        return to_iso(received_at)

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)

        parsed = parsed.astimezone(timezone.utc)
        difference = abs((parsed - received_at).total_seconds())

        if difference > settings.max_clock_skew_sec:
            return to_iso(received_at)

        return to_iso(parsed)

    except (ValueError, TypeError):
        return to_iso(received_at)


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
            payload=json.dumps(payload, ensure_ascii=False),
        )
    )


def process_observation(
    db: Session,
    topic: str,
    payload: bytes,
) -> bool:
    """
    Обрабатывает MQTT-наблюдение и сохраняет его в БД.
    Возвращает True, если наблюдение записано.
    """
    received_at = utc_now()

    try:
        message_text = payload.decode("utf-8")
        data = json.loads(message_text)
        observation = ObservationMessage.model_validate(data)

    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
        add_system_event(
            db,
            event_type="invalid_message",
            object_id=None,
            payload={
                "topic": topic,
                "reason": str(exc),
                "message": payload[:500].decode("utf-8", errors="replace"),
            },
        )
        db.commit()
        logger.warning("Некорректное MQTT-сообщение из %s: %s", topic, exc)
        return False

    # Ожидаемый топик: timkey/scanners/{scanner_id}/observations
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
            payload={"topic": topic, "reason": "Unexpected topic format"},
        )
        db.commit()
        return False

    scanner_id_from_topic = topic_parts[2]

    if scanner_id_from_topic != observation.scanner_id:
        add_system_event(
            db,
            event_type="invalid_message",
            object_id=observation.scanner_id,
            payload={
                "topic": topic,
                "reason": "scanner_id in topic does not match payload",
            },
        )
        db.commit()
        return False

    scanner = db.get(Scanner, observation.scanner_id)

    if scanner is None:
        add_system_event(
            db,
            event_type="invalid_message",
            object_id=observation.scanner_id,
            payload={"topic": topic, "reason": "Unknown scanner"},
        )
        db.commit()
        logger.warning("Получено сообщение от незарегистрированного сканера: %s",
                       observation.scanner_id)
        return False

    beacon = db.query(Key).filter(
        Key.beacon_id == observation.beacon_id
    ).first()

    if beacon is None or not beacon.active:
        add_system_event(
            db,
            event_type="unknown_beacon",
            object_id=observation.beacon_id,
            payload={"scanner_id": observation.scanner_id},
        )
        db.commit()
        logger.warning("Неизвестный или неактивный маячок: %s",
                       observation.beacon_id)
        return False

    # Зону берём из БД по зарегистрированному сканеру.
    db.add(
        Observation(
            beacon_id=observation.beacon_id,
            scanner_id=scanner.scanner_id,
            zone_id=scanner.zone_id,
            observed_at=parse_observed_at(observation.observed_at, received_at),
            received_at=to_iso(received_at),
            rssi_dbm=observation.rssi_dbm,
            packets=observation.packets,
            battery_percent=observation.battery_percent,
        )
    )

    scanner.last_seen_at = to_iso(received_at)

    if scanner.status != "online":
        scanner.status = "online"
        add_system_event(
            db,
            event_type="scanner_online",
            object_id=scanner.scanner_id,
            payload={"source": "observation"},
        )

    db.commit()

    logger.info(
        "Сохранено наблюдение: scanner=%s beacon=%s RSSI=%s",
        observation.scanner_id,
        observation.beacon_id,
        observation.rssi_dbm,
    )
    return True


def process_scanner_status(
    db: Session,
    topic: str,
    payload: bytes,
) -> bool:
    """Обрабатывает статус online/offline от сканера."""
    topic_parts = topic.split("/")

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
            payload={"topic": topic, "reason": "Unexpected status topic"},
        )
        db.commit()
        return False

    scanner_id = topic_parts[2]

    try:
        status = payload.decode("utf-8").strip().lower()
    except UnicodeDecodeError:
        status = ""

    if status not in {"online", "offline"}:
        add_system_event(
            db,
            event_type="invalid_message",
            object_id=scanner_id,
            payload={"topic": topic, "reason": "Status must be online or offline"},
        )
        db.commit()
        return False

    scanner = db.get(Scanner, scanner_id)

    if scanner is None:
        add_system_event(
            db,
            event_type="invalid_message",
            object_id=scanner_id,
            payload={"topic": topic, "reason": "Unknown scanner"},
        )
        db.commit()
        return False

    if scanner.status != status:
        scanner.status = status
        add_system_event(
            db,
            event_type=f"scanner_{status}",
            object_id=scanner_id,
            payload={"source": "status_topic"},
        )

    db.commit()
    return True


class MQTTManager:
    def __init__(self):
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="timkey_server",
        )
        self.client.username_pw_set(
            settings.mqtt_username,
            settings.mqtt_password,
        )

        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.on_disconnect = self._on_disconnect

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            logger.info("Подключено к MQTT-брокеру")

            topics = [
                (f"{settings.mqtt_topic_prefix}/scanners/+/observations", 0),
                (f"{settings.mqtt_topic_prefix}/scanners/+/status", 0),
            ]
            client.subscribe(topics)
            logger.info("Подписки MQTT оформлены")
        else:
            logger.error("Ошибка подключения к MQTT: %s", reason_code)

    def _on_disconnect(
        self, client, userdata, disconnect_flags, reason_code, properties
    ):
        logger.warning("Соединение с MQTT-брокером потеряно: %s", reason_code)

    def _on_message(self, client, userdata, msg):
        db = SessionLocal()

        try:
            if msg.topic.endswith("/observations"):
                process_observation(db, msg.topic, msg.payload)
            elif msg.topic.endswith("/status"):
                process_scanner_status(db, msg.topic, msg.payload)
            else:
                logger.warning("Получено сообщение из неизвестного топика: %s",
                               msg.topic)

        except Exception:
            db.rollback()
            logger.exception("Ошибка при обработке MQTT-сообщения из %s", msg.topic)

        finally:
            db.close()

    def start(self):
        logger.info(
            "Подключение к MQTT %s:%s...",
            settings.mqtt_host,
            settings.mqtt_port,
        )

        try:
            self.client.connect(settings.mqtt_host, settings.mqtt_port, 60)
            self.client.loop_start()
            logger.info("MQTT-клиент запущен")
        except Exception:
            logger.exception(
                "Не удалось подключиться к MQTT-брокеру. "
                "Сервер продолжит работу без MQTT."
            )

    def stop(self):
        self.client.loop_stop()
        self.client.disconnect()


mqtt_manager = MQTTManager()