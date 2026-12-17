#pragma once
// DFPlayer Mini (right watch): queue of track ids, /MP3/NNNN.mp3 on the microSD card.
// Runs entirely in the main loop (call service() often).
#include <Arduino.h>

namespace audio {

void begin();
uint8_t play(const uint16_t* ids, uint8_t n, bool append);   // returns proto::AckStatus
void stop();
void setVolume(uint8_t v);
uint8_t volume();
void service(uint32_t nowMs);
bool popEvent(uint8_t& state, uint16_t& id, uint8_t& reason);   // proto::AudioState, proto::AudioReason
const char* reasonText(uint8_t reason);                         // short Indonesian text (<= 20 chars)
bool playing();
// 0 = waiting for the module, 1 = answered (files = number of files on the card), 2 = never answered
uint8_t readyState(uint16_t& files);

}  // namespace audio
