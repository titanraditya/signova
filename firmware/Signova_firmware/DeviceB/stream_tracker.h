#pragma once
#include <stdint.h>

// Pelacak urutan frame_index per stream (logika murni, tanpa dependensi Arduino -> bisa diuji di PC).
//  - frame_index < yang diharapkan  -> duplikat/terlambat: dibuang, dihitung
//  - frame_index > yang diharapkan  -> gap: frame hilang dihitung, TIDAK diinterpolasi
//  - stream_id baru                 -> statistik direset, frame yang hilang sejak indeks 0 dihitung
class StreamTracker {
 public:
  void reset() { *this = StreamTracker(); }
  // return true jika paket membawa data baru (boleh diteruskan), false jika duplikat/terlambat
  bool onPacket(uint8_t streamId, uint32_t frameIndex, uint8_t nFrames) {
    if (!_active || streamId != _sid) {
      uint32_t streams = _streams + 1;
      *this = StreamTracker();
      _streams = streams;
      _active = true;
      _sid = streamId;
      _expected = 0;
    }
    _pkts++;
    int32_t d = (int32_t)(frameIndex - _expected);
    if (d < 0) { _dupLate++; return false; }
    if (d > 0) {
      _lost += (uint32_t)d;
      _gaps++;
      if ((uint32_t)d > _longest) _longest = (uint32_t)d;
    }
    _recv += nFrames;
    _expected = frameIndex + nFrames;
    return true;
  }
  bool     active() const { return _active; }
  uint8_t  streamId() const { return _sid; }
  uint32_t expected() const { return _expected; }
  uint32_t pkts() const { return _pkts; }
  uint32_t framesRecv() const { return _recv; }
  uint32_t framesLost() const { return _lost; }
  uint32_t gapEvents() const { return _gaps; }
  uint32_t longestGap() const { return _longest; }
  uint32_t dupLate() const { return _dupLate; }
  uint32_t streams() const { return _streams; }
 private:
  bool _active = false;
  uint8_t _sid = 0;
  uint32_t _expected = 0, _pkts = 0, _recv = 0, _lost = 0, _gaps = 0, _longest = 0, _dupLate = 0, _streams = 0;
};
