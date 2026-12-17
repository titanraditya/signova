#pragma once
#include <Arduino.h>
#include "ui_types.h"

// GatewayTask: pemilik tunggal state perangkat, TX ESP-NOW, dan TX BLE.
// Menghubungkan Device A (ESP-NOW), sensor lokal B, aplikasi (BLE), tombol/OLED (UI), mikrofon, dan DFPlayer.
namespace gateway {
enum UserCmd : uint8_t {          // perintah debug dari Serial (bench tanpa aplikasi)
  UC_SENSOR_ON = 1, UC_SENSOR_OFF, UC_MIC_ON, UC_MIC_OFF, UC_PLAY_TEST, UC_STOP_AUDIO,
  UC_RESET_STATS, UC_TOGGLE_PRINT, UC_TOGGLE_VERBOSE, UC_SCAN, UC_TIME
};
bool begin();
bool postUser(uint8_t c);
bool postButton(uint8_t btn, bool longPress);   // btn: 1 atau 2 (dari loop/UI)
bool snapshot(UiSnapshot& out);                 // salinan state terakhir untuk UI
}
