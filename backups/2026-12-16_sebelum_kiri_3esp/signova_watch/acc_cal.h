#pragma once
// Accelerometer calibration per TCA channel (offset + scale per chip axis), kept in the watch's flash (NVS).
//   a_cal = (a_raw - offset) * scale        (m/s^2, chip axes, before AXIS_MAP)
// Measured once per glove with tools/watch_check_gui.py (6 hand poses, ellipsoid fit) and sent with the
// serial command  "K <ch> <ox> <oy> <oz> <sx> <sy> <sz>"  ("K <ch> clear" removes it).
// Keyed by channel, not by sensor slot, so it stays with the physical sensor if SENSOR_TCA_CH changes.
#include <Arduino.h>

namespace acccal {

struct Cal {
  float offset[3];
  float scale[3];
};

void begin();                                  // load all channels from flash
bool get(uint8_t ch, Cal& out);                // false = not calibrated (identity)
bool set(uint8_t ch, const Cal& c);            // validates, stores in flash
bool clear(uint8_t ch);
uint8_t mask();                                // bit ch = calibrated

inline bool plausible(const Cal& c) {
  for (int k = 0; k < 3; k++)
    if (!(fabsf(c.offset[k]) < 3.0f) || !(c.scale[k] > 0.7f && c.scale[k] < 1.3f)) return false;   // also rejects NaN
  return true;
}

}  // namespace acccal
