#!/bin/sh
# Compile the watch firmware with arduino-cli.
#   ./build.sh                 -> right + left, Mahony (default)
#   ./build.sh right dmp       -> one variant
#   ./build.sh right mahony upload /dev/ttyACM0
set -e
cd "$(dirname "$0")"
# USB CDC On Boot = Enabled (in this core the menu value for "Enabled" is "default"; "cdc" means DISABLED)
FQBN="esp32:esp32:XIAO_ESP32S3:USBMode=hwcdc,CDCOnBoot=default"
build() {   # $1 = right|left, $2 = mahony|dmp, [$3 = upload, $4 = port]
  side=SIDE_RIGHT_WATCH; [ "$1" = left ] && side=SIDE_LEFT_WATCH
  fusion=FUSION_MODE_MAHONY; [ "$2" = dmp ] && fusion=FUSION_MODE_DMP
  out="build/$1_$2"
  echo "== $1 / $2"
  arduino-cli compile --fqbn "$FQBN" --output-dir "$out" \
    --build-property "compiler.cpp.extra_flags=-DSIGNOVA_SIDE=$side -DFUSION_MODE=$fusion" \
    --warnings default . 2>&1 | grep -E "error|warning: |Sketch uses|Global variables" || true
  [ -f "$out/signova_watch.ino.bin" ] || { echo "BUILD FAILED"; exit 1; }
  if [ "$3" = upload ]; then
    arduino-cli upload --fqbn "$FQBN" -p "$4" --input-dir "$out" .
  fi
}
if [ $# -eq 0 ]; then
  build right mahony; build left mahony
else
  build "$@"
fi
