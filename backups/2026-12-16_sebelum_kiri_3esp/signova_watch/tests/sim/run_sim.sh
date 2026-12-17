#!/bin/sh
# Run the unmodified watch firmware on the PC against simulated hardware (right + left watch).
set -e
cd "$(dirname "$0")"
SRC=../..
OUT=${TMPDIR:-/tmp}/signova_watch_sim
mkdir -p "$OUT"
rc=0
for side in RIGHT LEFT; do
  g++ -std=c++17 -O1 -g -pthread -Wall -Wno-unused-function -Iinclude -I"$SRC" \
    -DSIGNOVA_SIDE=SIDE_${side}_WATCH -DFUSION_MODE=FUSION_MODE_MAHONY \
    sim_main.cpp "$SRC/imu.cpp" "$SRC/imu_raw.cpp" "$SRC/i2c_bus.cpp" "$SRC/ble_link.cpp" \
    "$SRC/display.cpp" "$SRC/audio_player.cpp" "$SRC/acc_cal.cpp" -o "$OUT/sim_$side"
  "$OUT/sim_$side" || rc=1
  echo
done
exit $rc
