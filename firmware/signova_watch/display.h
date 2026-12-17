#pragma once
// OLED 128x64 (right watch). Rendering happens in RAM; the bus is used only to push the
// 8-pixel rows that changed (about 3 ms each), so the sensor task is never blocked for long.
#include <Arduino.h>

namespace display {

struct UiState {
  bool connected, streaming, calibrating, biasOk, playing, timeSet;
  uint8_t okMask;
  uint32_t localSecondsOfDay;   // valid if timeSet
};

void begin();
void setText(const uint8_t* utf8, uint8_t len, bool prompt);   // len 0 = clear
void showButton(uint8_t btn, uint8_t kind);                    // short feedback line
void showMessage(const char* ascii, uint32_t ms);              // e.g. calibration result
void service(uint32_t nowMs, const UiState& st);

}  // namespace display
