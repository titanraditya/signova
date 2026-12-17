#!/usr/bin/env bash
# Build a release APK to give to other people: WITHOUT the replay clips (assets/replay, derived from
# WL-BISINDO / CAPSI; development builds only). Signed with the debug key (decision 2026-12-16): moving to
# a release key later means recipients must uninstall first.
# One APK per CPU type (one universal APK is ~140 MB, mostly ONNX Runtime x3):
#   tools/build_share_apk.sh   ->  dist/signova-<version>-arm64.apk   (almost every phone since ~2017)
#                                  dist/signova-<version>-arm32.apk   (old / very cheap phones)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/app"
FLUTTER="${FLUTTER:-$HOME/development/flutter/bin/flutter}"
HOLD="$(mktemp -d)"
restore() {
  if [ -d "$HOLD/replay" ]; then rm -rf "$APP/assets/replay"; mv "$HOLD/replay" "$APP/assets/replay"; fi
  rmdir "$HOLD" 2>/dev/null || true
}
trap restore EXIT
if [ -d "$APP/assets/replay" ]; then mv "$APP/assets/replay" "$HOLD/replay"; fi
mkdir -p "$APP/assets/replay/words" "$APP/assets/replay/letters"   # listed in pubspec: must exist
cd "$APP"
"$FLUTTER" build apk --release --split-per-abi --target-platform android-arm,android-arm64
VERSION="$(grep '^version:' pubspec.yaml | awk '{print $2}' | tr '+' '_')"
mkdir -p "$ROOT/dist"
for pair in arm64-v8a:arm64 armeabi-v7a:arm32; do
  OUT="$ROOT/dist/signova-$VERSION-${pair#*:}.apk"
  cp "build/app/outputs/flutter-apk/app-${pair%%:*}-release.apk" "$OUT"
  if unzip -l "$OUT" | grep -q 'assets/replay/.*\.csv'; then echo "ERROR: replay clips in $OUT" >&2; exit 1; fi
  echo "$OUT ($(du -h "$OUT" | cut -f1))"
done
