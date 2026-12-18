/*
 * DOOM-TRACER // BATTLEWORLD RELIC HUNT
 * ESP32 Connectionless BLE Beacon (ESP32 Arduino Core 4.0.0+ BLE API)
 *
 * Broadcasts at +9 dBm every 50 ms (~20 Hz) with scan response disabled
 * so multiple phones can stream live RSSI via watchAdvertisements()
 * without GATT connection locks or timeouts.
 */

#include <Arduino.h>
#include <BLE.h>
#include <esp_bt.h>

// Team-specific BLE Identity (matches config.json)
#define BLE_DEVICE_NAME  "LATVERIA-RELIC-01"
#define BLE_SERVICE_UUID "4fafc201-1fb5-459e-8fcc-c5c9c331914b"

// 50 ms advertising interval (~20 packets/sec for smooth Kalman RSSI filtering)
#define ADV_INTERVAL_MS 50

static const BLEUUID RELIC_SVC_UUID(BLE_SERVICE_UUID);
unsigned long lastStatusPrint = 0;

const char* txPowerToString(esp_power_level_t lvl) {
  switch (lvl) {
    case ESP_PWR_LVL_N12: return "-12 dBm";
    case ESP_PWR_LVL_N9:  return "-9 dBm";
    case ESP_PWR_LVL_N6:  return "-6 dBm";
    case ESP_PWR_LVL_N3:  return "-3 dBm";
    case ESP_PWR_LVL_N0:  return "0 dBm";
    case ESP_PWR_LVL_P3:  return "+3 dBm";
    case ESP_PWR_LVL_P6:  return "+6 dBm";
    case ESP_PWR_LVL_P9:  return "+9 dBm";
    default:              return "UNKNOWN";
  }
}

void setup() {
  Serial.begin(115200);
  delay(500);

  Serial.println();
  Serial.println("==========================================");
  Serial.println(" DOOM-TRACER // CONNECTIONLESS BLE BEACON ");
  Serial.println("==========================================");

  BTStatus initStatus = BLE.begin(BLE_DEVICE_NAME);
  if (!initStatus) {
    Serial.printf("[BLE] Init FAILED (%s)\n", initStatus.toString());
    while (true) {
      delay(1000);
    }
  }

  // Maximum +9 dBm TX power for 40-80m outdoor multi-phone beacon range
  esp_ble_tx_power_set(ESP_BLE_PWR_TYPE_ADV, ESP_PWR_LVL_P9);

  BLEAdvertising adv = BLE.getAdvertising();
  adv.addServiceUUID(RELIC_SVC_UUID);
  adv.setName(BLE_DEVICE_NAME);
  adv.setScanResponse(false);
  adv.setInterval(ADV_INTERVAL_MS, ADV_INTERVAL_MS);

  BTStatus advStatus = adv.start();
  if (!advStatus) {
    Serial.printf("[BLE] Advertising FAILED (%s)\n", advStatus.toString());
    while (true) {
      delay(1000);
    }
  }

  esp_power_level_t txPower = esp_ble_tx_power_get(ESP_BLE_PWR_TYPE_ADV);
  Serial.println("[BLE] Status      : ADVERTISING LIVE (CONNECTIONLESS)");
  Serial.print("[BLE] Device Name : ");
  Serial.println(BLE.getDeviceName());
  Serial.print("[BLE] Service UUID: ");
  Serial.println(RELIC_SVC_UUID.toString());
  Serial.print("[BLE] MAC Address : ");
  Serial.println(BLE.getAddress().toString());
  Serial.print("[BLE] TX Power    : ");
  Serial.println(txPowerToString(txPower));
  Serial.println("[BLE] Interval    : 50 ms (20 Hz)");
  Serial.println("==========================================");
}

void loop() {
  unsigned long now = millis();
  if (now - lastStatusPrint >= 5000) {
    lastStatusPrint = now;
    esp_power_level_t txPower = esp_ble_tx_power_get(ESP_BLE_PWR_TYPE_ADV);
    Serial.print("[HEARTBEAT] Broadcasting ");
    Serial.print(BLE.getDeviceName());
    Serial.print(" | UUID: ");
    Serial.print(RELIC_SVC_UUID.toString());
    Serial.print(" | TX: ");
    Serial.println(txPowerToString(txPower));
  }
  delay(100);
}
