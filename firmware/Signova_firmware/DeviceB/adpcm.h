#pragma once
// IMA/DVI ADPCM 4 bit untuk audio mikrofon + pemrosesan INMP441. Logika murni (tanpa Arduino), diuji di PC.
// Konvensi nibble: sampel ke-0 di nibble RENDAH byte, sampel ke-1 di nibble TINGGI (urutan WAV IMA).
#include <stdint.h>
#include <stddef.h>

namespace adpcm {

static constexpr int16_t STEP_TABLE[89] = {
      7,     8,     9,    10,    11,    12,    13,    14,    16,    17,
     19,    21,    23,    25,    28,    31,    34,    37,    41,    45,
     50,    55,    60,    66,    73,    80,    88,    97,   107,   118,
    130,   143,   157,   173,   190,   209,   230,   253,   279,   307,
    337,   371,   408,   449,   494,   544,   598,   658,   724,   796,
    876,   963,  1060,  1166,  1282,  1411,  1552,  1707,  1878,  2066,
   2272,  2499,  2749,  3024,  3327,  3660,  4026,  4428,  4871,  5358,
   5894,  6484,  7132,  7845,  8630,  9493, 10442, 11487, 12635, 13899,
  15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767
};
static constexpr int8_t INDEX_TABLE[8] = {-1, -1, -1, -1, 2, 4, 6, 8};

struct State { int16_t predictor = 0; uint8_t index = 0; };

inline int16_t reconstruct(State& s, uint8_t code) {
  int step = STEP_TABLE[s.index];
  int vpdiff = step >> 3;
  if (code & 4) vpdiff += step;
  if (code & 2) vpdiff += step >> 1;
  if (code & 1) vpdiff += step >> 2;
  int pred = s.predictor;
  pred += (code & 8) ? -vpdiff : vpdiff;
  if (pred > 32767) pred = 32767;
  if (pred < -32768) pred = -32768;
  s.predictor = (int16_t)pred;
  int idx = (int)s.index + INDEX_TABLE[code & 7];
  if (idx < 0) idx = 0;
  if (idx > 88) idx = 88;
  s.index = (uint8_t)idx;
  return s.predictor;
}

inline uint8_t encodeSample(State& s, int16_t sample) {
  int step = STEP_TABLE[s.index];
  int diff = (int)sample - (int)s.predictor;
  uint8_t code = 0;
  if (diff < 0) { code = 8; diff = -diff; }
  int t = step;
  if (diff >= t) { code |= 4; diff -= t; }
  t >>= 1;
  if (diff >= t) { code |= 2; diff -= t; }
  t >>= 1;
  if (diff >= t) { code |= 1; }
  reconstruct(s, code);   // perbarui status persis seperti dekoder
  return code;
}

// n harus genap. out berukuran n/2 byte. State diperbarui (dipakai sebagai awal chunk berikutnya jika berkesinambungan).
inline size_t encodeBlock(State& s, const int16_t* pcm, size_t n, uint8_t* out) {
  for (size_t i = 0; i + 1 < n; i += 2) {
    uint8_t lo = encodeSample(s, pcm[i]);
    uint8_t hi = encodeSample(s, pcm[i + 1]);
    out[i / 2] = (uint8_t)(lo | (hi << 4));
  }
  return n / 2;
}

inline void decodeBlock(State s, const uint8_t* in, size_t n, int16_t* pcm) {
  for (size_t i = 0; i < n; i += 2) {
    uint8_t b = in[i / 2];
    pcm[i] = reconstruct(s, b & 0x0F);
    pcm[i + 1] = reconstruct(s, b >> 4);
  }
}

}  // namespace adpcm

// Penghapus DC (high-pass orde 1, R ~ 0.99) pada domain 24 bit.
struct DcBlocker {
  int32_t xPrev = 0;
  int64_t yPrev = 0;
  int32_t process(int32_t x) {
    int64_t y = (int64_t)x - xPrev + ((yPrev * 32440) >> 15);
    xPrev = x;
    yPrev = y;
    return (int32_t)y;
  }
};

// INMP441: data 24 bit rata-kiri dalam slot 32 bit. gainShift 0..6 = penguatan 2^gainShift terhadap 16 bit teratas.
inline int16_t sample24_to_pcm16(int32_t s24, int gainShift, bool& clipped) {
  int32_t v = s24 >> (8 - gainShift);
  if (v > 32767) { clipped = true; return 32767; }
  if (v < -32768) { clipped = true; return -32768; }
  return (int16_t)v;
}

inline void convert_block(const int32_t* raw32, size_t n, int gainShift, DcBlocker& dc, int16_t* out, bool& clipped) {
  if (gainShift < 0) gainShift = 0;
  if (gainShift > 6) gainShift = 6;
  for (size_t i = 0; i < n; i++) {
    int32_t s24 = raw32[i] >> 8;
    out[i] = sample24_to_pcm16(dc.process(s24), gainShift, clipped);
  }
}
