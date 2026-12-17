#pragma once
#include <stdint.h>
#include "app_protocol.h"
#include "wall_clock.h"
// Snapshot state untuk UI (loop/OLED). Ditulis HANYA oleh GatewayTask, dibaca UI lewat mailbox (queue panjang 1).
constexpr uint8_t UI_TEXT_MAX = 200;
constexpr uint8_t UI_ERR_MAX  = 28;
// Halaman per mode: IDLE (jam) = 4 (digital, analog, kalender, diagnostik); mode lain = 2 (utama, diagnostik)
inline uint8_t pagesForMode(uint8_t mode) { return mode == SMODE_IDLE ? 4 : 2; }

struct UiSnapshot {
  uint8_t  mode, linkA, aMask, bMask, page, playQueue, volume;
  bool     aUsed, phone, sensorOn, micOn, micMuted, recGesture, recVoice, playing, lostOverlay;
  uint16_t mtu, playingId, textVersion, errorVersion, activity;   // activity naik setiap tombol/perintah/event (bangunkan layar)
  bool     peek;
  uint32_t uptimeS;
  WallClock clock;
  uint32_t lostFrames, droppedB, audioOverruns, heapMinKb;
  int8_t   rssiA;
  char     text[UI_TEXT_MAX];
  char     error[UI_ERR_MAX];
};
