#!/bin/sh
# Compile the watch firmware with arduino-cli.
#   ./build.sh                          -> right (S3) + left 3 ESP: hub, nodeA, nodeB (C3), Mahony
#   ./build.sh right dmp                -> one variant
#   ./build.sh right mahony upload /dev/ttyACM0
#   ./build.sh hub mahony upload /dev/ttyACM0      (left glove, ESP utama)
#   ./build.sh nodeA mahony upload /dev/ttyACM0    (left glove, ESP-A)   nodeB likewise
# Left glove board: ESP32-C3 Super Mini (other C3 board: FQBN_C3=esp32:esp32:XIAO_ESP32C3:CDCOnBoot=default ./build.sh hub)
set -e
cd "$(dirname "$0")"
# NimBLE-Arduino writes past an array when the controller's connection handle is >= 4 (left hub, ESP32-C3):
# the library must carry the Signova patch (../patch_nimble.py, idempotent).
python3 ../patch_nimble.py --check >/dev/null || { echo "NimBLE-Arduino belum ditambal: jalankan  python3 ../patch_nimble.py"; exit 1; }
# USB CDC On Boot = Enabled (in this core the menu value for "Enabled" is "default"; "cdc" means DISABLED)
FQBN_S3="esp32:esp32:XIAO_ESP32S3:USBMode=hwcdc,CDCOnBoot=default"
FQBN_C3=${FQBN_C3:-"esp32:esp32:nologo_esp32c3_super_mini:CDCOnBoot=default"}
build() {   # $1 = right|hub|nodeA|nodeB, $2 = mahony|dmp, [$3 = upload, $4 = port]
  fusion=FUSION_MODE_MAHONY; [ "$2" = dmp ] && fusion=FUSION_MODE_DMP
  case "$1" in
    right)    fqbn=$FQBN_S3; defs="-DSIGNOVA_SIDE=SIDE_RIGHT_WATCH" ;;
    hub)      fqbn=$FQBN_C3; defs="-DSIGNOVA_SIDE=SIDE_LEFT_WATCH -DSIGNOVA_ROLE=ROLE_HUB" ;;
    nodeA)    fqbn=$FQBN_C3; defs="-DSIGNOVA_SIDE=SIDE_LEFT_WATCH -DSIGNOVA_ROLE=ROLE_NODE -DSIGNOVA_NODE_ID=0" ;;
    nodeB)    fqbn=$FQBN_C3; defs="-DSIGNOVA_SIDE=SIDE_LEFT_WATCH -DSIGNOVA_ROLE=ROLE_NODE -DSIGNOVA_NODE_ID=1" ;;
    *) echo "unknown target $1 (right|hub|nodeA|nodeB)"; exit 1 ;;
  esac
  out="build/$1_$2"
  echo "== $1 / $2 ($fqbn)"
  arduino-cli compile --fqbn "$fqbn" --output-dir "$out" \
    --build-property "compiler.cpp.extra_flags=$defs -DFUSION_MODE=$fusion" \
    --warnings default . 2>&1 | grep -E "error|warning: |Sketch uses|Global variables" || true
  [ -f "$out/signova_watch.ino.bin" ] || { echo "BUILD FAILED"; exit 1; }
  if [ "$3" = upload ]; then
    arduino-cli upload --fqbn "$fqbn" -p "$4" --input-dir "$out" .
  fi
}
if [ $# -eq 0 ]; then
  build right mahony; build hub mahony; build nodeA mahony; build nodeB mahony
else
  build "$1" "${2:-mahony}" "$3" "$4"
fi
