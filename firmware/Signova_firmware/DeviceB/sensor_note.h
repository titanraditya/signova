#pragma once
// Satu notifikasi sensor siap kirim ke ponsel (dari Device A lewat ESP-NOW atau dari sensor lokal B). Tanpa dependensi Arduino.
#include <stdint.h>
#include "protocol.h"
struct SensNote {
  uint8_t  source, stream_id, flags, n_frames, ok_mask;
  uint32_t frame_index;
  FramePayload f[MAX_FRAMES_PER_PKT];
};
