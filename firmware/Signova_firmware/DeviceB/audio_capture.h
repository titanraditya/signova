#pragma once
#include <Arduino.h>
#include "app_protocol.h"

// Pemilik tunggal I2S RX (INMP441). Menghasilkan chunk 20 ms ADPCM; tidak ada operasi jaringan/file di sini.
namespace audio {
struct AudioChunk { uint8_t len; uint8_t data[sizeof(AudioChunkHdr) + APP_AUDIO_ADPCM_BYTES]; };

bool begin();                       // siapkan I2S (channel mati) + queue + task (idle sampai setEnabled)
void setEnabled(bool on);           // mulai/hentikan capture (aman dari task lain)
bool enabled();
bool popChunk(AudioChunk& c);       // non-blocking, dari GatewayTask
void flush();                       // kosongkan queue
bool muted();                       // chunk terakhir di-mute (speaker aktif)
uint32_t overruns();                // chunk dibuang karena Gateway/BLE lambat
uint32_t readErrors();
}
