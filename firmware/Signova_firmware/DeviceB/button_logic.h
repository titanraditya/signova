#pragma once
// Debounce + short/long press tanpa delay. Logika murni (diuji di PC).
#include <stdint.h>
enum class BtnEv : uint8_t { NONE = 0, SHORT, LONG };

class ButtonLogic {
 public:
  explicit ButtonLogic(uint16_t debounceMs = 25, uint16_t longMs = 800) : _deb(debounceMs), _long(longMs) {}
  // rawPressed: level mentah (true = ditekan). Panggil sesering mungkin dari loop().
  // LONG dipicu saat durasi tahan mencapai batas (satu kali); SHORT dipicu saat dilepas jika LONG belum terpicu.
  BtnEv update(bool rawPressed, uint32_t now) {
    if (rawPressed != _raw) { _raw = rawPressed; _rawSince = now; }
    if (_raw != _stable && (uint32_t)(now - _rawSince) >= _deb) {
      _stable = _raw;
      if (_stable) { _pressAt = now; _longFired = false; }
      else return _longFired ? BtnEv::NONE : BtnEv::SHORT;
    }
    if (_stable && !_longFired && (uint32_t)(now - _pressAt) >= _long) { _longFired = true; return BtnEv::LONG; }
    return BtnEv::NONE;
  }
  bool pressed() const { return _stable; }
 private:
  uint16_t _deb, _long;
  bool _raw = false, _stable = false, _longFired = false;
  uint32_t _rawSince = 0, _pressAt = 0;
};
