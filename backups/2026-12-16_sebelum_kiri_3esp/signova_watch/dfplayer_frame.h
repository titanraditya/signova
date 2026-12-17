#pragma once
// DFPlayer Mini serial frames (9600 8N1): 7E FF 06 CMD FB P1 P2 CK_H CK_L EF.
// Checksum = -(FF + 06 + CMD + FB + P1 + P2) (16 bit). Pure C++, unit-tested on the PC.
#include <stdint.h>

namespace dfp {

constexpr uint8_t CMD_PLAY_MP3 = 0x12;   // /MP3/NNNN.mp3, param = NNNN
constexpr uint8_t CMD_VOLUME = 0x06;     // 0..30
constexpr uint8_t CMD_STOP = 0x16;
constexpr uint8_t CMD_RESET = 0x0C;
constexpr uint8_t CMD_QUERY_TF_FILES = 0x48;   // answer: same code, param = number of files on the card
constexpr uint8_t EV_CARD_ONLINE = 0x3F;       // sent by the module after power-up (param bit1 = TF card)
constexpr uint8_t EV_TF_FINISHED = 0x3D; // track finished (module -> MCU)
constexpr uint8_t EV_ERROR = 0x40;

inline void build(uint8_t out[10], uint8_t cmd, uint16_t param, bool feedback = false) {
  out[0] = 0x7E; out[1] = 0xFF; out[2] = 0x06; out[3] = cmd; out[4] = feedback ? 1 : 0;
  out[5] = (uint8_t)(param >> 8); out[6] = (uint8_t)param;
  uint16_t sum = 0;
  for (int i = 1; i <= 6; i++) sum += out[i];
  uint16_t ck = (uint16_t)(0 - sum);
  out[7] = (uint8_t)(ck >> 8); out[8] = (uint8_t)ck; out[9] = 0xEF;
}

// Incremental parser for frames coming from the module. Returns true when a valid frame is complete.
class Parser {
 public:
  uint8_t cmd = 0;
  uint16_t param = 0;
  bool feed(uint8_t b) {
    if (_n == 0 && b != 0x7E) return false;
    _buf[_n++] = b;
    if (_n < 10) return false;
    _n = 0;
    if (_buf[9] != 0xEF || _buf[1] != 0xFF || _buf[2] != 0x06) return false;
    uint16_t sum = 0;
    for (int i = 1; i <= 6; i++) sum += _buf[i];
    uint16_t ck = (uint16_t)((_buf[7] << 8) | _buf[8]);
    if ((uint16_t)(sum + ck) != 0) return false;
    cmd = _buf[3];
    param = (uint16_t)((_buf[5] << 8) | _buf[6]);
    return true;
  }
 private:
  uint8_t _buf[10];
  uint8_t _n = 0;
};

}  // namespace dfp
