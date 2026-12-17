// Signova Device B (Main Unit) - firmware lengkap
// Board: XIAO_ESP32S3, Arduino-ESP32 core 3.1.1. USB CDC On Boot: Enabled. Library: NimBLE-Arduino (2.x), U8g2.
// Serial debug: s/x = sensor ON/OFF (A + B lokal), a/z = mic ON/OFF, k = tes putar ID 1-3, o = stop audio,
//               c = scan I2C per channel TCA (sensor lokal), t = cetak waktu jam, r = reset statistik, p = cetak frame, v = verbose, h = bantuan
#include "config.h"
#include "protocol.h"
#include "espnow_manager.h"
#include "ble_link.h"
#include "audio_capture.h"
#include "playback.h"
#include "display_manager.h"
#include "button_logic.h"
#include "gateway.h"
#include "i2c_bus.h"
#include "local_sensors.h"

static ButtonLogic btn1(BUTTON_DEBOUNCE_MS, BUTTON_LONG_MS), btn2(BUTTON_DEBOUNCE_MS, BUTTON_LONG_MS);
static uint32_t lastFrameMs = 0;

static void fatal(const char* msg) {
  Serial.printf("[BOOT] FATAL: %s. Berhenti.\n", msg);
  while (true) delay(1000);
}

void setup() {
  Serial.begin(115200);
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 2000) delay(10);
  Serial.printf("\n[BOOT] Signova Device B v%u.%u\n", FW_VER_MAJOR, FW_VER_MINOR);

  pinMode(PIN_BTN1, INPUT_PULLUP);
  pinMode(PIN_BTN2, INPUT_PULLUP);

  if (!i2cbus::begin()) fatal("mutex I2C gagal");              // bus I2C dibagi OLED + sensor lokal
  if (ENABLE_DISPLAY) display::begin();                       // tanpa OLED firmware tetap jalan
  if (ENABLE_LOCAL_SENSORS && !localsensors::begin()) Serial.println("[BOOT] WARN: sensor lokal tidak aktif");
  if (!espnow::begin()) fatal("ESP-NOW gagal init");
  if (ENABLE_PLAYBACK && !playback::begin()) Serial.println("[BOOT] WARN: playback tidak aktif");
  if (ENABLE_AUDIO && !audio::begin()) Serial.println("[BOOT] WARN: audio input tidak aktif");
  if (ENABLE_BLE && !ble::begin()) Serial.println("[BOOT] WARN: BLE tidak aktif (hanya mode bench Serial)");
  Serial.printf("[BOOT] modul: display=%d sensorLokal=%d playback=%d audio=%d ble=%d\n", ENABLE_DISPLAY, ENABLE_LOCAL_SENSORS, ENABLE_PLAYBACK, ENABLE_AUDIO, ENABLE_BLE);
  espnow::applyCoexPreference();                              // setelah BLE: ESP-NOW dan BLE berbagi satu radio
  espnow::logRadioInfo();
  if (!gateway::begin()) fatal("gateway gagal");
  Serial.println("[BOOT] siap. Ketik 'h' untuk bantuan debug.");
}

// loop() = UI: tombol + render OLED. Tidak ada operasi jaringan/file di sini.
void loop() {
  uint32_t now = millis();

  BtnEv e1 = btn1.update(digitalRead(PIN_BTN1) == LOW, now);
  if (e1 != BtnEv::NONE) gateway::postButton(1, e1 == BtnEv::LONG);
  BtnEv e2 = btn2.update(digitalRead(PIN_BTN2) == LOW, now);
  if (e2 != BtnEv::NONE) gateway::postButton(2, e2 == BtnEv::LONG);

  while (Serial.available()) {
    switch (Serial.read()) {
      case 's': gateway::postUser(gateway::UC_SENSOR_ON); break;
      case 'x': gateway::postUser(gateway::UC_SENSOR_OFF); break;
      case 'a': gateway::postUser(gateway::UC_MIC_ON); break;
      case 'z': gateway::postUser(gateway::UC_MIC_OFF); break;
      case 'k': gateway::postUser(gateway::UC_PLAY_TEST); break;
      case 'o': gateway::postUser(gateway::UC_STOP_AUDIO); break;
      case 'c': gateway::postUser(gateway::UC_SCAN); break;
      case 't': gateway::postUser(gateway::UC_TIME); break;
      case 'r': gateway::postUser(gateway::UC_RESET_STATS); break;
      case 'p': gateway::postUser(gateway::UC_TOGGLE_PRINT); break;
      case 'v': gateway::postUser(gateway::UC_TOGGLE_VERBOSE); break;
      case 'h': Serial.println("[CMD] s/x=sensor on/off a/z=mic on/off k=tes putar 1-3 o=stop audio c=scan I2C TCA t=waktu jam r=reset p=print frame v=verbose"); break;
      default: break;
    }
  }

  if (now - lastFrameMs >= UI_FRAME_MS) {
    lastFrameMs = now;
    UiSnapshot snap;
    if (gateway::snapshot(snap)) display::render(snap, now);
  }
  delay(2);                                                   // beri waktu ke task lain; tombol tetap dipoll ±500 Hz
}
