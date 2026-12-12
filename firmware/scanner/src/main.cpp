/*
 * ТимКлюч — прошивка стационарного BLE-сканера на ESP32-WROOM-32.
 *
 * Что делает плата:
 *   1. Подключается к Wi-Fi стенда и переподключается сама при обрыве.
 *   2. Синхронизирует часы по NTP (UTC). Без синхронизации поле observed_at
 *      не отправляется — время наблюдения подставит сервер.
 *   3. Подключается к MQTT-брокеру с «последней волей» (Last Will):
 *      если плата пропадёт, брокер сам опубликует offline в её топик статуса.
 *   4. Непрерывно пассивно сканирует BLE и разбирает iBeacon-рекламу,
 *      принимая только маячки с UUID проекта.
 *   5. Раз в секунду публикует по одному JSON на каждый увиденный маячок:
 *      максимальный RSSI за цикл и число принятых пакетов.
 *
 * Прошивка ничего не знает про зоны, базу данных и алгоритмы — она только
 * честно сообщает «кого видела и насколько громко». Зону определяет сервер.
 *
 * Контракт сообщений: docs/mqtt-contract.md (раздел 6 манифеста).
 */

#include <Arduino.h>
#include <WiFi.h>
#include <mqtt_client.h>
#include <esp_timer.h>
#include <atomic>
#include <ArduinoJson.h>
#include <NimBLEDevice.h>

#include <freertos/semphr.h>
#include <string.h>
#include <time.h>

#include "secrets.h"

// =====================================================================
// 1. Параметры прошивки
// =====================================================================

// Длительность одного цикла накопления наблюдений.
// Контракт: одно сообщение на маячок за цикл в 1 секунду.
static const uint32_t CYCLE_MS = 1000;
static const char FIRMWARE_VERSION[] = "1.1.0";
static const uint32_t TELEMETRY_MS = 15000;

// Сколько разных маячков плата может учитывать за один цикл.
static const uint8_t MAX_BEACONS = 16;

// Интервалы повторных попыток подключения, мс.
static const uint32_t WIFI_RETRY_MS = 10000;
static const uint32_t MQTT_RETRY_MS = 3000;

// Как часто повторять запрос времени, пока часы не синхронизированы, мс.
static const uint32_t NTP_RETRY_MS = 30000;

// Любое время меньше этой метки считаем «часы не синхронизированы»
// (1 января 2024 года в формате Unix time).
static const time_t TIME_VALID_AFTER = 1704067200;

// Как часто печатать в Serial сообщение про чужие iBeacon, мс.
// Нужно, чтобы команда могла подсмотреть UUID своих маячков.
static const uint32_t FOREIGN_LOG_PERIOD_MS = 10000;

// Интервал и окно NimBLE заданы в миллисекундах: 80 % времени слушаем,
// остальное оставляем Wi-Fi (у BLE и Wi-Fi одна антенна).
static const uint16_t SCAN_INTERVAL = 100;
static const uint16_t SCAN_WINDOW = 80;

// =====================================================================
// 2. Глобальное состояние
// =====================================================================

// Топики строятся один раз в setup() из MQTT_TOPIC_PREFIX и SCANNER_ID.
static char topicObservations[128];
static char topicStatus[128];
static char topicTelemetry[128];

static esp_mqtt_client_handle_t mqtt = nullptr;
static std::atomic<bool> connected{false};
static std::atomic<bool> telemetryRequested{false};

// UUID маячков проекта в двоичном виде (16 байт) и признак его корректности.
static uint8_t beaconUuid[16];
static bool beaconUuidValid = false;

// Таблица накопления за текущий цикл. Заполняется из обратного вызова BLE
// (отдельная задача FreeRTOS), читается и очищается в loop(), поэтому
// доступ к ней защищён мьютексом.
struct BeaconSlot {
    bool used;
    uint16_t major;
    uint16_t minor;
    int8_t best_rssi;
    uint16_t packets;
};

static BeaconSlot slots[MAX_BEACONS];
static SemaphoreHandle_t slotsMutex = nullptr;
static uint64_t blePackets = 0;  // Под защитой slotsMutex, с момента запуска ESP32.

static uint32_t lastCycleMs = 0;
static uint32_t lastWifiAttemptMs = 0;
static uint32_t lastMqttAttemptMs = 0;
static uint32_t lastHeartbeatMs = 0;
static uint32_t lastTelemetryMs = 0;
static uint32_t lastNtpAttemptMs = 0;
static uint32_t lastForeignLogMs = 0;

static bool wifiWasConnected = false;
static bool timeSynced = false;
static bool ntpRequested = false;

// =====================================================================
// 3. Вспомогательные функции
// =====================================================================

/* Переводит один шестнадцатеричный символ в число 0..15, иначе -1. */
static int hexDigit(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* Разбирает BEACON_UUID (32 hex-символа) в 16 байт. */
static bool parseBeaconUuid(const char* text, uint8_t* out) {
    if (text == nullptr || strlen(text) != 32) return false;

    for (int i = 0; i < 16; i++) {
        int high = hexDigit(text[i * 2]);
        int low = hexDigit(text[i * 2 + 1]);
        if (high < 0 || low < 0) return false;
        out[i] = (uint8_t)((high << 4) | low);
    }
    return true;
}

/* Печатает UUID в привычном виде 8-4-4-4-12. */
static void printUuid(const uint8_t* uuid) {
    for (int i = 0; i < 16; i++) {
        Serial.printf("%02x", uuid[i]);
        if (i == 3 || i == 5 || i == 7 || i == 9) Serial.print('-');
    }
}

/*
 * Пишет текущее время UTC в формате ISO 8601 (2026-10-28T09:10:26Z).
 * Возвращает false, если часы ещё не синхронизированы, — тогда поле
 * observed_at в сообщение не попадает.
 */
static bool nowIso8601(char* out, size_t size) {
    time_t raw = time(nullptr);
    if (raw < TIME_VALID_AFTER) return false;

    struct tm utc;
    gmtime_r(&raw, &utc);
    return strftime(out, size, "%Y-%m-%dT%H:%M:%SZ", &utc) > 0;
}

// =====================================================================
// 4. Приём BLE-рекламы
// =====================================================================

/*
 * Запоминает один принятый пакет маячка: максимальный RSSI за цикл
 * и счётчик пакетов. Вызывается из задачи BLE.
 */
static void registerHit(uint16_t major, uint16_t minor, int rssi) {
    if (slotsMutex == nullptr) return;
    if (xSemaphoreTake(slotsMutex, pdMS_TO_TICKS(20)) != pdTRUE) return;

    ++blePackets;
    int free_slot = -1;

    for (uint8_t i = 0; i < MAX_BEACONS; i++) {
        if (slots[i].used) {
            if (slots[i].major == major && slots[i].minor == minor) {
                if (rssi > slots[i].best_rssi) slots[i].best_rssi = (int8_t)rssi;
                if (slots[i].packets < 0xFFFF) slots[i].packets++;
                xSemaphoreGive(slotsMutex);
                return;
            }
        } else if (free_slot < 0) {
            free_slot = i;
        }
    }

    // Маячок встретился впервые за этот цикл — занимаем свободную ячейку.
    if (free_slot >= 0) {
        slots[free_slot].used = true;
        slots[free_slot].major = major;
        slots[free_slot].minor = minor;
        slots[free_slot].best_rssi = (int8_t)rssi;
        slots[free_slot].packets = 1;
    }

    xSemaphoreGive(slotsMutex);
}

/* Раз в FOREIGN_LOG_PERIOD_MS сообщает про iBeacon с чужим UUID. */
static void noteForeignBeacon(const uint8_t* uuid, uint16_t major, uint16_t minor) {
    uint32_t now = millis();
    if (now - lastForeignLogMs < FOREIGN_LOG_PERIOD_MS) return;
    lastForeignLogMs = now;

    Serial.print("[ble] чужой iBeacon, UUID=");
    printUuid(uuid);
    Serial.printf(" major=%u minor=%u (не наш, пропущен)\n", major, minor);
}

/*
 * Обратный вызов NimBLE: срабатывает на каждый принятый рекламный пакет.
 *
 * Разбираем manufacturer data по формату iBeacon:
 *   [0..1]   company ID 0x004C (Apple), в эфире идёт младшим байтом вперёд: 4C 00
 *   [2]      тип данных 0x02
 *   [3]      длина оставшейся части 0x15 (21 байт)
 *   [4..19]  UUID, 16 байт
 *   [20..21] Major, big-endian
 *   [22..23] Minor, big-endian
 *   [24]     заявленная мощность передатчика (не используем)
 */
class ScanCallbacks : public NimBLEAdvertisedDeviceCallbacks {
    void onResult(NimBLEAdvertisedDevice* device) override {
        if (!device->haveManufacturerData()) return;

        std::string data = device->getManufacturerData();
        if (data.size() < 25) return;

        const uint8_t* raw = reinterpret_cast<const uint8_t*>(data.data());

        if (raw[0] != 0x4C || raw[1] != 0x00) return;  // не Apple -> не iBeacon
        if (raw[2] != 0x02 || raw[3] != 0x15) return;  // не кадр iBeacon

        const uint8_t* uuid = raw + 4;
        uint16_t major = (uint16_t)((raw[20] << 8) | raw[21]);
        uint16_t minor = (uint16_t)((raw[22] << 8) | raw[23]);

        if (!beaconUuidValid || memcmp(uuid, beaconUuid, 16) != 0) {
            noteForeignBeacon(uuid, major, minor);
            return;
        }

        const int rssi = device->getRSSI();
        if (rssi >= -127 && rssi <= 0) registerHit(major, minor, rssi);
    }
};

static ScanCallbacks scanCallbacks;

/* Запускает бесконечное пассивное сканирование. */
static void startScan() {
    NimBLEScan* scan = NimBLEDevice::getScan();
    // Пассивное сканирование: iBeacon передаёт всё нужное в самой рекламе,
    // запрашивать дополнительные данные (scan request) незачем.
    scan->setMaxResults(0);  // Только callback, без списка всех устройств в памяти.
    scan->setActiveScan(false);
    scan->setInterval(SCAN_INTERVAL);
    scan->setWindow(SCAN_WINDOW);
    // Второй аргумент (wantDuplicates) = true: нам нужен каждый пакет,
    // а не первое обнаружение устройства — по числу пакетов и максимуму
    // RSSI строится наблюдение.
    scan->setAdvertisedDeviceCallbacks(&scanCallbacks, true);
    scan->start(0, nullptr, false);  // 0 — сканировать без ограничения времени
}

// =====================================================================
// 5. Wi-Fi, NTP и MQTT
// =====================================================================

/* Поддерживает подключение к Wi-Fi, не блокируя основной цикл. */
static void ensureWifi() {
    if (WiFi.status() == WL_CONNECTED) {
        if (!wifiWasConnected) {
            wifiWasConnected = true;
            Serial.printf("[wifi] подключено к \"%s\", IP=%s, RSSI=%d dBm\n",
                          WIFI_SSID, WiFi.localIP().toString().c_str(), WiFi.RSSI());
            // После каждого подключения заново просим время у NTP.
            ntpRequested = false;
        }
        return;
    }

    if (wifiWasConnected) {
        wifiWasConnected = false;
        Serial.println("[wifi] связь потеряна, переподключаемся");
    }

    uint32_t now = millis();
    if (now - lastWifiAttemptMs < WIFI_RETRY_MS) return;
    lastWifiAttemptMs = now;

    // disconnect() здесь не вызываем: он прервал бы уже начатое подключение,
    // а ассоциация с точкой доступа занимает несколько секунд.
    Serial.printf("[wifi] попытка подключения к \"%s\"...\n", WIFI_SSID);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
}

/*
 * Запрашивает время по NTP и следит, синхронизированы ли часы.
 * Без интернета плата продолжает работать, просто без observed_at.
 */
static void ensureTime() {
    if (WiFi.status() != WL_CONNECTED) return;

    if (!ntpRequested) {
        ntpRequested = true;
        lastNtpAttemptMs = millis();
        // Смещение 0 и 0: системное время храним прямо в UTC.
        configTime(0, 0, NTP_SERVER);
        Serial.printf("[ntp] запрошено время у %s\n", NTP_SERVER);
    }

    if (timeSynced) return;

    if (time(nullptr) >= TIME_VALID_AFTER) {
        timeSynced = true;
        char iso[32];
        if (nowIso8601(iso, sizeof(iso))) {
            Serial.printf("[ntp] часы синхронизированы: %s\n", iso);
        }
        return;
    }

    // Время всё ещё не пришло — повторяем запрос.
    if (millis() - lastNtpAttemptMs >= NTP_RETRY_MS) {
        ntpRequested = false;
    }
}

// MQTT поддерживает соединение в отдельной задаче ESP-IDF.
static void onMqtt(void*, esp_event_base_t, int32_t event, void*) {
    if (event == MQTT_EVENT_CONNECTED) {
        connected.store(true);
        esp_mqtt_client_enqueue(mqtt, topicStatus, "online", 6, 1, true, true);
        telemetryRequested.store(true);
        Serial.println("[mqtt] подключено");
    } else if (event == MQTT_EVENT_DISCONNECTED) {
        connected.store(false);
        Serial.println("[mqtt] связь с брокером потеряна");
    }
}

static void ensureMqtt() {
    if (WiFi.status() != WL_CONNECTED) return;
    if (mqtt) {
        // Без маячков сервер судит о доступности по топику статуса.
        if (connected.load() && millis() - lastHeartbeatMs >= 30000) {
            lastHeartbeatMs = millis();
            esp_mqtt_client_enqueue(mqtt, topicStatus, "online", 6, 1, true, true);
        }
        return;
    }
    if (millis() - lastMqttAttemptMs < MQTT_RETRY_MS) return;
    lastMqttAttemptMs = millis();
    esp_mqtt_client_config_t config{};
    config.host = MQTT_HOST;
    config.port = MQTT_PORT;
    config.transport = MQTT_TRANSPORT_OVER_TCP;
    config.username = MQTT_USER;
    config.password = MQTT_PASSWORD;
    config.client_id = SCANNER_ID;
    config.keepalive = 15;
    config.lwt_topic = topicStatus;
    config.lwt_msg = "offline";
    config.lwt_qos = 1;
    config.lwt_retain = 1;
    mqtt = esp_mqtt_client_init(&config);
    if (!mqtt) return;
    if (esp_mqtt_client_register_event(mqtt, MQTT_EVENT_ANY, onMqtt, nullptr) != ESP_OK ||
        esp_mqtt_client_start(mqtt) != ESP_OK) {
        esp_mqtt_client_destroy(mqtt);
        mqtt = nullptr;
        Serial.println("[mqtt] ошибка запуска клиента");
    }
}

// =====================================================================
// 6. Диагностика и публикация наблюдений
// =====================================================================

// Диагностика не зависит от того, есть ли поблизости маячки.
static void publishTelemetry() {
    if (!connected.load() || WiFi.status() != WL_CONNECTED) return;
    const uint32_t now = millis();
    if (!telemetryRequested.exchange(false) && now - lastTelemetryMs < TELEMETRY_MS) return;
    lastTelemetryMs = now;

    uint64_t packets = 0;
    if (slotsMutex != nullptr) {
        if (xSemaphoreTake(slotsMutex, pdMS_TO_TICKS(20)) != pdTRUE) return;
        packets = blePackets;
        xSemaphoreGive(slotsMutex);
    }

    JsonDocument doc;
    doc["scanner_id"] = SCANNER_ID;
    doc["source"] = "esp32";
    doc["firmware_version"] = FIRMWARE_VERSION;
    // В отличие от millis(), 64-битный таймер не обнуляется через 49 суток.
    doc["uptime_sec"] = esp_timer_get_time() / 1000000LL;
    doc["wifi_rssi_dbm"] = WiFi.RSSI();
    doc["ble_packets"] = packets;
    doc["ble_scanning"] = slotsMutex && beaconUuidValid && NimBLEDevice::getScan()->isScanning();
    char payload[320];
    const size_t length = serializeJson(doc, payload, sizeof(payload));
    if (doc.overflowed() || length == 0 || length >= sizeof(payload) ||
        esp_mqtt_client_enqueue(mqtt, topicTelemetry, payload, length, 0, false, true) < 0) {
        Serial.println("[telemetry] ошибка публикации");
    }
}

/*
 * Завершает цикл накопления: забирает снимок таблицы, очищает её
 * и публикует по одному сообщению на каждый увиденный маячок.
 */
static void publishCycle() {
    BeaconSlot snapshot[MAX_BEACONS];

    if (slotsMutex == nullptr) return;
    if (xSemaphoreTake(slotsMutex, pdMS_TO_TICKS(50)) != pdTRUE) return;

    memcpy(snapshot, slots, sizeof(slots));
    memset(slots, 0, sizeof(slots));  // очищаем таблицу под следующий цикл

    xSemaphoreGive(slotsMutex);

    char iso[32];
    bool haveTime = nowIso8601(iso, sizeof(iso));

    int seen = 0;

    for (uint8_t i = 0; i < MAX_BEACONS; i++) {
        if (!snapshot[i].used) continue;
        seen++;

        // beacon_id по контракту: "bcn-<Major>-<Minor>".
        char beaconId[32];
        snprintf(beaconId, sizeof(beaconId), "bcn-%u-%u",
                 (unsigned)snapshot[i].major, (unsigned)snapshot[i].minor);

        JsonDocument doc;
        doc["scanner_id"] = SCANNER_ID;
        doc["beacon_id"] = beaconId;
        doc["rssi_dbm"] = snapshot[i].best_rssi;
        doc["packets"] = snapshot[i].packets;
        // observed_at — необязательное поле. Отправляем только при исправных
        // часах, иначе сервер подставит своё время приёма.
        if (haveTime) doc["observed_at"] = iso;
        // battery_percent не отправляем: обычный iBeacon не передаёт заряд.

        char payload[224];
        size_t length = serializeJson(doc, payload, sizeof(payload));

        bool published = false;
        if (length > 0 && length < sizeof(payload) && connected.load()) {
            published = esp_mqtt_client_enqueue(mqtt, topicObservations, payload, length, 0, false, true) >= 0;
        }

        Serial.printf("[cycle] %s rssi=%d packets=%u -> %s\n",
                      beaconId, (int)snapshot[i].best_rssi,
                      (unsigned)snapshot[i].packets,
                      published ? "в очереди MQTT" : "НЕ отправлено");
    }

    if (seen == 0) {
        Serial.printf("[cycle] маячки не обнаружены (wifi=%s mqtt=%s)\n",
                      WiFi.status() == WL_CONNECTED ? "да" : "нет",
                      connected.load() ? "да" : "нет");
    }
}

// =====================================================================
// 7. setup / loop
// =====================================================================

void setup() {
    Serial.begin(115200);
    delay(300);

    Serial.println();
    Serial.println("=== ТимКлюч: BLE-сканер ===");
    Serial.printf("scanner_id: %s\n", SCANNER_ID);
    Serial.printf("firmware: %s\n", FIRMWARE_VERSION);

    // Собираем топики один раз.
    snprintf(topicObservations, sizeof(topicObservations),
             "%s/scanners/%s/observations", MQTT_TOPIC_PREFIX, SCANNER_ID);
    snprintf(topicStatus, sizeof(topicStatus),
             "%s/scanners/%s/status", MQTT_TOPIC_PREFIX, SCANNER_ID);
    snprintf(topicTelemetry, sizeof(topicTelemetry),
             "%s/scanners/%s/telemetry", MQTT_TOPIC_PREFIX, SCANNER_ID);

    Serial.printf("топик наблюдений: %s\n", topicObservations);
    Serial.printf("топик статуса:    %s\n", topicStatus);
    Serial.printf("топик телеметрии: %s\n", topicTelemetry);

    beaconUuidValid = parseBeaconUuid(BEACON_UUID, beaconUuid);
    if (beaconUuidValid) {
        Serial.print("UUID маячков проекта: ");
        printUuid(beaconUuid);
        Serial.println();
    } else {
        Serial.println("ВНИМАНИЕ: BEACON_UUID в secrets.h задан неверно "
                       "(нужны 32 шестнадцатеричных символа). "
                       "Наблюдения отправляться не будут.");
    }

    memset(slots, 0, sizeof(slots));
    slotsMutex = xSemaphoreCreateMutex();

    WiFi.mode(WIFI_STA);
    // Переподключением занимается и сам драйвер Wi-Fi, ensureWifi() только
    // подстраховывает его, если автоматика не справилась.
    WiFi.setAutoReconnect(true);
    // Отключаем энергосбережение Wi-Fi: плата питается от сети, а задержки
    // при одновременной работе BLE и Wi-Fi нам не нужны.
    WiFi.setSleep(false);

    lastWifiAttemptMs = millis() - WIFI_RETRY_MS;

    NimBLEDevice::init("");
    startScan();
    Serial.println("[ble] сканирование запущено");

    lastCycleMs = millis();
}

void loop() {
    ensureWifi();
    ensureTime();
    ensureMqtt();
    publishTelemetry();

    // Если сканирование по какой-то причине остановилось, поднимаем заново.
    if (!NimBLEDevice::getScan()->isScanning()) {
        Serial.println("[ble] сканирование остановилось, перезапуск");
        startScan();
    }

    // Конец цикла накопления: публикуем итоги.
    if (millis() - lastCycleMs >= CYCLE_MS) {
        lastCycleMs = millis();
        publishCycle();
    }

    // Короткая пауза: длинных delay() в цикле быть не должно.
    delay(10);
}
