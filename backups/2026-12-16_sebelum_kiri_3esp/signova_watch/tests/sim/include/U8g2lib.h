#pragma once
// PC stand-in for U8g2 (subset used by display.cpp). Keeps a 1 KB frame buffer, records the strings
// drawn in the last frame, and sends real I2C traffic to 0x3C on updateDisplayArea/sendBuffer
// (with the transfer time of a 400 kHz bus) so the shared-bus locking is exercised.
#include "Arduino.h"
#include <Wire.h>
#include <vector>
#include <string>

#define U8G2_R0 0
#define U8X8_PIN_NONE 255
static const uint8_t u8g2_font_5x7_tf[1] = {0}, u8g2_font_6x10_tf[1] = {0}, u8g2_font_7x13_tf[1] = {0},
                     u8g2_font_logisoso24_tn[1] = {0};

namespace simoled {
void frameDrawn(const std::vector<std::string>& strs);   // harness hook
void rowsSent(int n);
}

class SimU8g2 {
 public:
  SimU8g2(int, int) {}
  void setI2CAddress(uint8_t a) { _addr = a >> 1; }
  void setBusClock(uint32_t) {}
  bool begin() { return true; }
  void clearBuffer() { memset(_buf, 0, sizeof(_buf)); _strs.clear(); _hash = 1; }
  void setFont(const uint8_t*) {}
  void setPowerSave(int) {}
  void drawStr(int x, int y, const char* s) {
    _strs.push_back(s);
    for (const char* p = s; *p; p++) {   // mark pixels so rows really differ
      _hash = _hash * 31 + (uint8_t)*p + x * 7 + y;
      int row = (y - 1) / 8;
      if (row < 0) row = 0;
      if (row > 7) row = 7;
      _buf[row * 128 + ((x + (p - s) * 6) & 127)] ^= (uint8_t)(_hash | 1);
    }
    simoled::frameDrawn(_strs);
  }
  void drawHLine(int, int y, int) { _buf[(y / 8) * 128] |= 1; }
  int getStrWidth(const char* s) { return 13 * (int)strlen(s); }
  uint8_t* getBufferPtr() { return _buf; }
  void sendBuffer() { for (int r = 0; r < 8; r++) updateDisplayArea(0, r, 16, 1); }
  void updateDisplayArea(int, int, int, int) {
    // 1 tile row = 128 data bytes + overhead, ~3 ms at 400 kHz
    Wire.beginTransmission(_addr);
    uint8_t chunk[129] = {0x40};
    Wire.write(chunk, sizeof(chunk));
    delayMicroseconds(3000);
    Wire.endTransmission();
    simoled::rowsSent(1);
  }

 private:
  uint8_t _addr = 0x3C;
  uint8_t _buf[1024] = {};
  std::vector<std::string> _strs;
  uint32_t _hash = 1;
};

typedef SimU8g2 U8G2_SH1106_128X64_NONAME_F_HW_I2C;
typedef SimU8g2 U8G2_SSD1306_128X64_NONAME_F_HW_I2C;
