#include <NimBLEDevice.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include <cmath>

// ================== НАСТРОЙКИ ==================
#define BOARD_NAME "ESP-A"                       // для следующих плат: ESP-B, ESP-C
const char* WIFI_SSID = "RGAU-WiFi";
const char* WIFI_PASS = "123456789";
const char* MQTT_HOST = "broker.emqx.io";        // стабильный публичный брокер
const int   MQTT_PORT = 1883;
const char* TOPIC_PREFIX = "pz-trk-8f3a/";       // уникальный префикс топика
// ================================================

struct BeaconTarget {
  const char* mac;
  const char* name;
  float measuredPower;
  float smoothRssi;
  bool  hasSmooth;
};

BeaconTarget beacons[] = {
  { "fc:b2:ea:08:2d:41", "Kabinet 204", -55.0, 0, false },
  { "f8:b3:2a:96:ca:2b", "Kabinet 208", -55.0, 0, false },
  { "f8:28:ec:fe:28:cd", "Kabinet 211", -55.0, 0, false },
};
const int BEACON_COUNT = sizeof(beacons) / sizeof(beacons[0]);

const float PATH_LOSS_EXP = 2.2;
const float ALPHA = 0.3;
const int LED_PIN = 2;

NimBLEScan* pScan;
WiFiClient espClient;
PubSubClient mqtt(espClient);
String clientId;

float rssiToMeters(float rssi, float p1) {
  return pow(10.0, (p1 - rssi) / (10.0 * PATH_LOSS_EXP));
}

void connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  int t = 0;
  while (WiFi.status() != WL_CONNECTED && t < 20) { delay(500); t++; }
  if (WiFi.status() == WL_CONNECTED) Serial.printf("WiFi OK, IP=%s\n", WiFi.localIP().toString().c_str());
  else Serial.println("WiFi FAIL");
}

void connectMqtt() {
  if (mqtt.connected()) return;
  if (mqtt.connect(clientId.c_str())) Serial.println("MQTT OK");
  else Serial.printf("MQTT FAIL rc=%d\n", mqtt.state());
}

void setup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT);
  NimBLEDevice::init("");
  pScan = NimBLEDevice::getScan();
  pScan->setActiveScan(true);
  pScan->setInterval(100);
  pScan->setWindow(99);
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setBufferSize(1024);   // буфер под большой JSON (иначе pub FAIL)
  clientId = String(BOARD_NAME) + "-" + String((uint32_t)(ESP.getEfuseMac() & 0xFFFFFF), HEX);
  Serial.printf("=== %s boot ===\n", BOARD_NAME);
  Serial.printf("clientId: %s | topic: %s%s\n", clientId.c_str(), TOPIC_PREFIX, BOARD_NAME);
  connectWifi();
}

void loop() {
  connectWifi();
  if (WiFi.status() == WL_CONNECTED) connectMqtt();
  mqtt.loop();

  NimBLEScanResults res = pScan->start(1, false);
  int  bestRssi[BEACON_COUNT];
  bool seen[BEACON_COUNT];
  for (int b = 0; b < BEACON_COUNT; b++) { bestRssi[b] = -127; seen[b] = false; }

  for (uint16_t i = 0; i < res.getCount(); i++) {
    NimBLEAdvertisedDevice d = res.getDevice(i);
    String mac = String(d.getAddress().toString().c_str());
    int r = d.getRSSI();
    for (int b = 0; b < BEACON_COUNT; b++)
      if (mac == beacons[b].mac) { seen[b] = true; if (r > bestRssi[b]) bestRssi[b] = r; }
  }

  String json = "{\"board\":\"" + String(BOARD_NAME) + "\",\"beacons\":[";
  for (int b = 0; b < BEACON_COUNT; b++) {
    if (b) json += ",";
    if (seen[b]) {
      if (!beacons[b].hasSmooth) { beacons[b].smoothRssi = bestRssi[b]; beacons[b].hasSmooth = true; }
      else beacons[b].smoothRssi = ALPHA * bestRssi[b] + (1 - ALPHA) * beacons[b].smoothRssi;
      float dist = rssiToMeters(beacons[b].smoothRssi, beacons[b].measuredPower);
      const char* zone = (dist < 2) ? "BLIZKO" : (dist < 5) ? "SREDNE" : "DALEKO";
      Serial.printf("%s: rssi=%d smooth=%.1f dist=%.2f m zone=%s\n",
                    beacons[b].name, bestRssi[b], beacons[b].smoothRssi, dist, zone);
      json += "{\"name\":\"" + String(beacons[b].name) + "\",\"seen\":true,\"rssi\":" + String(bestRssi[b]) +
              ",\"dist\":" + String(dist, 2) + ",\"zone\":\"" + zone + "\"}";
    } else {
      beacons[b].hasSmooth = false;
      Serial.printf("%s: NOT visible\n", beacons[b].name);
      json += "{\"name\":\"" + String(beacons[b].name) + "\",\"seen\":false,\"rssi\":null,\"dist\":null,\"zone\":\"NONE\"}";
    }
  }
  json += "]}";

  if (mqtt.connected()) {
    String topic = String(TOPIC_PREFIX) + BOARD_NAME;
    if (mqtt.publish(topic.c_str(), json.c_str())) Serial.println("pub OK");
    else Serial.println("pub FAIL");
  }

  // ==== СВЕТОДИОД = ИНДИКАТОР СОСТОЯНИЯ ====
  if (WiFi.status() != WL_CONNECTED) {          // часто мигает - нет Wi-Fi
    digitalWrite(LED_PIN, HIGH); delay(100); digitalWrite(LED_PIN, LOW);
  } else if (!mqtt.connected()) {               // мигает средне - Wi-Fi есть, брокер недоступен
    digitalWrite(LED_PIN, HIGH); delay(400); digitalWrite(LED_PIN, LOW);
  } else {                                      // горит постоянно - всё хорошо, данные шлются
    digitalWrite(LED_PIN, HIGH);
  }
}