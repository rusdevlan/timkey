# HTTP API

Базовый адрес локального сервера — `http://127.0.0.1:8000`. Интерактивные формы и полные JSON-схемы доступны по `/docs`, машиночитаемое описание — по `/openapi.json`. Для записи используйте Content-Type application/json.

| Метод и путь | Назначение |
|---|---|
| GET /api/health | status, db, mqtt_connected, server_time |
| GET /api/keys | Список ключей, фильтры status и zone_id |
| GET /api/keys/{key_id} | Карточка со статусом, зоной, last_seen_at и уверенностью |
| POST /api/keys | Создать связку по title и beacon_id |
| PUT /api/keys/{key_id} | Обновить поля, включая active |
| GET /api/keys/{key_id}/history | Наблюдения, смены зон и статусов за период from…to в ISO 8601. По умолчанию последний час. При выборке более 5000 наблюдений возвращается прореженный ряд и observations_truncated=true |
| GET /api/zones | Зоны и счётчики |
| POST /api/zones | Создать зону с zone_id и title |
| PUT /api/zones/{zone_id} | Обновить описание зоны |
| GET /api/scanners | Сканеры, зона установки и время контакта |
| POST /api/scanners | Зарегистрировать scanner_id, title и zone_id |
| PUT /api/scanners/{scanner_id} | Изменить карточку или зону установки |
| GET /api/events | Фильтры event_type и object_id, limit от 1 до 500, по умолчанию 100 |
| GET /api/reports/missing | Активные ключи со статусами потери или no_data, а также с давностью не менее minutes (≥1, по умолчанию 10) |

Например, `GET /api/keys?zone_id=z_storage&status=in_zone` вернёт массив связок на вахте. Для регистрации нового ключа отправьте `{"title":"Запасная связка","beacon_id":"bcn-1-4"}` на `POST /api/keys`. Успешное создание возвращает 201. При конфликте уникальности проверьте ответ 409, при неизвестном объекте — 404, при ошибке полей или параметров — 422. Серверное время и время истории передаются в UTC.
