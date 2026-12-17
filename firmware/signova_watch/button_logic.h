#pragma once
// Debounced push button: SHORT on release (< longMs), LONG fired once while still held (>= longMs).
// Pure C++, unit-tested on the PC. Feed it every loop with the raw level (true = pressed).
#include <stdint.h>

enum class BtnEvent : uint8_t { NONE = 0, SHORT = 1, LONG = 2 };

class ButtonLogic {
 public:
  uint16_t debounceMs = 25;
  uint16_t longMs = 1000;

  BtnEvent update(bool rawPressed, uint32_t nowMs) {
    if (rawPressed != _raw) { _raw = rawPressed; _rawSinceMs = nowMs; }
    if (rawPressed != _stable && (uint32_t)(nowMs - _rawSinceMs) >= debounceMs) {
      _stable = rawPressed;
      if (_stable) { _pressMs = nowMs; _longSent = false; }
      else if (!_longSent) return BtnEvent::SHORT;
    }
    if (_stable && !_longSent && (uint32_t)(nowMs - _pressMs) >= longMs) {
      _longSent = true;
      return BtnEvent::LONG;
    }
    return BtnEvent::NONE;
  }
  bool pressed() const { return _stable; }

 private:
  bool _raw = false, _stable = false, _longSent = false;
  uint32_t _rawSinceMs = 0, _pressMs = 0;
};
