# timkey

**ТимКлюч** показывает последнюю подтверждённую зону связки ключей и время её обнаружения. На связке закреплён iBeacon, а в каждой зоне установлен ESP32. Сервер сопоставляет серии измерений от разных сканеров и хранит историю в SQLite.

![Путь наблюдения от маячка до браузера](docs/architecture.png)

## Запуск с нуля

Для демонстрации нужны Python 3.12, Mosquitto 2.x и три терминала. Имитатор заменяет платы и маячки. Команды начинаются в корне репозитория.

1. В первом терминале настройте учётные записи и запустите [брокер Mosquitto](mosquitto/README.md).
2. Во втором создайте виртуальное окружение и файл настроек. При последующем запуске достаточно активировать существующее окружение.

**PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r backend/requirements.txt
Copy-Item .env.example .env
```

**bash**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
cp .env.example .env
```

3. В корневом `.env` задайте `MQTT_USERNAME=timkey_server`, его пароль в `MQTT_PASSWORD`, добавьте `SIM_MQTT_USERNAME=timkey_sim` и его пароль в `SIM_MQTT_PASSWORD`. Для брокера на том же компьютере подходят `MQTT_HOST=127.0.0.1` и `MQTT_PORT=1883`. Сохраните файл в UTF-8. Используйте отдельную БД пилота для демонстрации.
4. Создайте базу и запустите сервер. Инициализатор сам добавляет три зоны, три сканера и ключи bcn-1-1…bcn-1-3 в новую базу.

```sh
cd backend
python tools/init_db.py
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

5. В третьем терминале активируйте то же окружение, перейдите в `backend` и выполните `python tools/simulator.py --scenario move --seed 42`. Для остановки нажмите Ctrl+C.
6. Откройте [панель ключей](http://127.0.0.1:8000/). После нескольких циклов пересчёта появятся зоны и время последнего обнаружения. В сценарии move первая связка меняет комнату каждые 60 с сценария. Нажмите на ключ, чтобы увидеть график сигнала и историю, или откройте [справочники](http://127.0.0.1:8000/admin.html), чтобы добавить ключ и назначить комнату плате. Для диагностики проверьте [состояние сервера](http://127.0.0.1:8000/api/health): ожидаются `db="ok"` и `mqtt_connected=true`.

## Эксплуатация

- **Тесты.** В активированном окружении из `backend/` выполните `python -m pytest -q`.
- **Резервная копия.** Для стандартного DB_PATH из корня выполните команду ниже. Она использует механизм резервирования SQLite, в том числе при активном WAL. Для восстановления остановите сервер и укажите в DB_PATH путь к копии. При нестандартном DB_PATH замените исходный путь.

```sh
python -c "import sqlite3,datetime; from pathlib import Path; p=Path('backups'); p.mkdir(exist_ok=True); src=sqlite3.connect('file:backend/timkey.db?mode=ro',uri=True); dst=sqlite3.connect(p / (datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.db')); src.backup(dst); dst.close(); src.close()"
```

- **Платы.** Остановите имитатор и прошейте ESP32 с отдельными учётными записями. На каждой плате укажите адрес брокера в сети 2,4 ГГц. [Инструкция для ESP32](firmware/README.md).
- **Диагностика.** При `mqtt_connected=false` проверьте работающий listener, порт и пароль сервера. Если список ключей пуст, проверьте DB_PATH и вывод инициализатора. При статусе no_data проверьте `/api/scanners`, топики, права записи и `/api/events`. Если порт 8000 занят, выберите свободный через `--port` и измените адрес в браузере.

## Документация

[Сервер, база и имитатор](docs/backend.md) · [Веб-интерфейс](frontend/README.md) · [MQTT](docs/mqtt-contract.md) · [REST API](docs/api.md) · [Алгоритм зоны](docs/algorithm.md) · [Приёмка и эксперимент с CSV](docs/checklists/acceptance.md)
