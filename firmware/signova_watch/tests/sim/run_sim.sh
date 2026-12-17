#!/bin/sh
# Run the unmodified watch firmware on the PC against simulated hardware:
#   right watch, left hub = ESP utama (with simulated BLE nodes), left node (ESP-A / ESP-B).
set -e
cd "$(dirname "$0")"
SRC=../..
OUT=${TMPDIR:-/tmp}/signova_watch_sim
mkdir -p "$OUT"
rc=0
run() {   # $1 = name, $2.. = defines
  name=$1; shift
  g++ -std=c++17 -O1 -g -pthread -Wall -Wno-unused-function -Iinclude -I"$SRC" "$@" -DFUSION_MODE=FUSION_MODE_MAHONY \
    sim_main.cpp "$SRC/imu.cpp" "$SRC/imu_raw.cpp" "$SRC/i2c_bus.cpp" "$SRC/ble_link.cpp" \
    "$SRC/display.cpp" "$SRC/audio_player.cpp" "$SRC/acc_cal.cpp" "$SRC/nodes.cpp" "$SRC/node_main.cpp" \
    -o "$OUT/sim_$name"
  "$OUT/sim_$name" || rc=1
  echo
}
case "${1:-all}" in
  right|all) run RIGHT -DSIGNOVA_SIDE=SIDE_RIGHT_WATCH ;;
esac
case "${1:-all}" in   # right watch as built: DFPlayer BUSY pin not wired, module repeats "finished"
  right|nobusy|all) run RIGHT_NOBUSY -DSIGNOVA_SIDE=SIDE_RIGHT_WATCH -DSIM_DFP_NO_BUSY ;;
esac
case "${1:-all}" in
  hub|all) run HUB -DSIGNOVA_SIDE=SIDE_LEFT_WATCH -DSIGNOVA_ROLE=ROLE_HUB ;;
esac
case "${1:-all}" in
  node|all) run NODE_B -DSIGNOVA_SIDE=SIDE_LEFT_WATCH -DSIGNOVA_ROLE=ROLE_NODE -DSIGNOVA_NODE_ID=1 ;;
esac
exit $rc
