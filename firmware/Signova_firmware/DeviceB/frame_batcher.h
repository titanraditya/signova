#pragma once
// Menyusun frame sensor lokal menjadi note berisi N frame berurutan. Logika murni (diuji di PC).
//  - frame tidak berurutan (slot terlewat) -> note lama ditutup sebagai PARTIAL, note baru dimulai
//  - ok_mask note = AND ok_mask semua frame (sama dengan paket dari Device A)
#include <stdint.h>
#include <string.h>
#include "sensor_note.h"
#include "app_protocol.h"

class FrameBatcher {
 public:
  FrameBatcher(uint8_t source, uint8_t framesPerNote, uint8_t allMask)
      : _src(source), _fpn(framesPerNote < 1 ? 1 : (framesPerNote > MAX_FRAMES_PER_PKT ? MAX_FRAMES_PER_PKT : framesPerNote)), _all(allMask), _mask(allMask) {}
  void reset(uint8_t streamId) { _cnt = 0; _mask = _all; _stream = streamId; }
  // return jumlah note siap pada out[0..1]
  int add(uint32_t index, uint8_t okMask, const int16_t v[PROTO_FINGERS][6], SensNote out[2]) {
    int n = 0;
    if (_cnt > 0 && index != _start + _cnt) n += emit(out + n);
    if (_cnt == 0) { _start = index; _mask = _all; }
    memcpy(&_f[_cnt], v, sizeof(FramePayload));
    _mask &= okMask;
    _cnt++;
    if (_cnt >= _fpn) n += emit(out + n);
    return n;
  }
  int flush(SensNote out[1]) { return _cnt ? emit(out) : 0; }
  uint8_t pending() const { return _cnt; }
 private:
  int emit(SensNote* o) {
    o->source = _src; o->stream_id = _stream; o->n_frames = _cnt; o->ok_mask = _mask; o->frame_index = _start;
    o->flags = (uint8_t)(((_mask != _all) ? SNF_FAULT : 0) | ((_cnt < _fpn) ? SNF_PARTIAL : 0));
    memcpy(o->f, _f, (size_t)_cnt * sizeof(FramePayload));
    _cnt = 0; _mask = _all;
    return 1;
  }
  uint8_t _src, _fpn, _all, _mask, _cnt = 0, _stream = 0;
  uint32_t _start = 0;
  FramePayload _f[MAX_FRAMES_PER_PKT];
};
