#pragma once
// Frame serial DFPlayer Mini (10 byte): 7E FF 06 CMD FB P_HI P_LO CHK_HI CHK_LO EF. Logika murni (diuji di PC).
// Perintah yang dipakai firmware (verifikasi pada klon Anda bila ada perilaku berbeda):
//   0x06 volume (0..30)  0x12 putar /MP3/NNNN.mp3  0x16 stop  0x48 jumlah file TF (query)
// Umpan balik yang diproses: 0x3D selesai putar (param = nomor trek), 0x40 error (param = kode), 0x48 jumlah file.
#include <stdint.h>

enum DfpCmd : uint8_t { DFP_CMD_VOLUME = 0x06, DFP_CMD_PLAY_MP3 = 0x12, DFP_CMD_STOP = 0x16, DFP_CMD_QUERY_TF_FILES = 0x48 };
enum DfpFb  : uint8_t { DFP_FB_FINISHED = 0x3D, DFP_FB_ERROR = 0x40, DFP_FB_TF_FILES = 0x48 };
// Kode error mentah pada frame 0x40 menurut datasheet (verifikasi pada klon Anda):
//   0 sibuk, 1 sleep, 2 error RX serial, 3 checksum salah, 4 indeks file di luar rentang, 5 trek tidak ditemukan.
constexpr uint8_t DFP_ERR_RAW_OUT_OF_RANGE = 4;
constexpr uint8_t DFP_ERR_RAW_NOT_FOUND    = 5;

inline void dfp_build(uint8_t out[10], uint8_t cmd, uint16_t param, bool feedback = false) {
  out[0] = 0x7E; out[1] = 0xFF; out[2] = 0x06; out[3] = cmd; out[4] = feedback ? 1 : 0;
  out[5] = (uint8_t)(param >> 8); out[6] = (uint8_t)(param & 0xFF);
  uint16_t sum = 0;
  for (int i = 1; i <= 6; i++) sum = (uint16_t)(sum + out[i]);
  uint16_t chk = (uint16_t)(0 - sum);
  out[7] = (uint8_t)(chk >> 8); out[8] = (uint8_t)(chk & 0xFF); out[9] = 0xEF;
}

struct DfpMsg { uint8_t cmd; uint16_t param; };

class DfpParser {
 public:
  uint32_t badChecksum = 0, badFrame = 0;
  // Return true jika frame valid selesai (hasil di out).
  bool feed(uint8_t b, DfpMsg& out) {
    if (_n == 0) { if (b == 0x7E) _buf[_n++] = b; return false; }
    // Validasi header byte demi byte; jika salah, buang frame dan resinkron bila byte ini adalah 0x7E.
    if ((_n == 1 && b != 0xFF) || (_n == 2 && b != 0x06)) {
      badFrame++; _n = 0;
      if (b == 0x7E) _buf[_n++] = b;
      return false;
    }
    _buf[_n++] = b;
    if (_n < 10) return false;
    _n = 0;
    if (_buf[9] != 0xEF) { badFrame++; return false; }
    uint16_t sum = 0;
    for (int i = 1; i <= 6; i++) sum = (uint16_t)(sum + _buf[i]);
    uint16_t chk = (uint16_t)((_buf[7] << 8) | _buf[8]);
    if ((uint16_t)(sum + chk) != 0) { badChecksum++; return false; }
    out.cmd = _buf[3]; out.param = (uint16_t)((_buf[5] << 8) | _buf[6]);
    return true;
  }
 private:
  uint8_t _buf[10];
  uint8_t _n = 0;
};
