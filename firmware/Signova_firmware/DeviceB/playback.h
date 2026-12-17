#pragma once
#include <Arduino.h>
#include "playback_fsm.h"

// Pemilik tunggal UART DFPlayer (Serial1). Antrean ID, penanganan file hilang, stop, dan penanda mute mic.
namespace playback {
bool begin();
bool play(const uint16_t* ids, uint8_t n, bool replace);   // false jika queue perintah penuh
void stopAll();
void setVolume(uint8_t v);                                 // 0..30
bool popEvent(PbEvent& e);                                 // non-blocking
bool active();                                             // sedang/akan memutar (antrean tidak kosong)
uint8_t queued();
uint16_t current();
uint8_t volume();
uint16_t fileCount();                                      // jumlah file TF dari DFPlayer (0 = belum diketahui)
bool micMuted(uint32_t nowMs);                             // true selama playback + MIC_MUTE_TAIL_MS sesudahnya
}
