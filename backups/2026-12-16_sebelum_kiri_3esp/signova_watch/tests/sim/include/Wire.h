#pragma once
// PC stand-in for the ESP32 Wire (I2C master), forwarding to the simulated bus.
#include "Arduino.h"
#include <vector>

class TwoWire {
 public:
  bool begin(int, int, uint32_t) { return true; }
  bool begin() { return true; }
  bool end() { return true; }
  void setClock(uint32_t) {}
  void setTimeOut(uint16_t) {}
  void beginTransmission(uint8_t addr) { simhw::i2cBegin(); _addr = addr; _tx.clear(); }
  size_t write(uint8_t b) { _tx.push_back(b); return 1; }
  size_t write(const uint8_t* d, size_t n) { _tx.insert(_tx.end(), d, d + n); return n; }
  uint8_t endTransmission(bool stop = true) {
    int r = simhw::i2cWrite(_addr, _tx.data(), _tx.size());
    if (stop || r != 0) simhw::i2cEnd();
    return (uint8_t)r;
  }
  uint8_t requestFrom(uint8_t addr, uint8_t n, uint8_t stop = 1) {
    (void)stop;
    _rx.assign(n, 0);
    size_t got = simhw::i2cRead(addr, _rx.data(), n);
    _rx.resize(got);
    _pos = 0;
    simhw::i2cEnd();
    return (uint8_t)got;
  }
  int available() { return (int)(_rx.size() - _pos); }
  int read() { return _pos < _rx.size() ? _rx[_pos++] : -1; }

 private:
  uint8_t _addr = 0;
  std::vector<uint8_t> _tx, _rx;
  size_t _pos = 0;
};

extern TwoWire Wire;
