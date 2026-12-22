// ESP32-S3 / ESP32 USB Serial Check-In Beacon (NO BLE)
// Set LIFEBOAT_NUMBER (1..5) for each team's physical relic enclosure.

#define LIFEBOAT_NUMBER 1
#define USB_SERIAL_ID   "ESP32-BOAT-01"
#define HARDWARE_TOKEN  "RELIC_HW_TOKEN_2026"

void setup() {
  Serial.begin(115200);
  delay(300);
}

void loop() {
  Serial.printf("LIFEBOAT=%d|USB_SERIAL=%s|TOKEN=%s\n", LIFEBOAT_NUMBER, USB_SERIAL_ID, HARDWARE_TOKEN);
  delay(1500);
}
