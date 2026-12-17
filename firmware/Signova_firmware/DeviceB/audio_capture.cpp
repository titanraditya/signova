#include "audio_capture.h"
#include "config.h"
#include "adpcm.h"
#include "playback.h"
#include "driver/i2s_std.h"
#include <atomic>

static_assert(sizeof(AudioChunkHdr) + APP_AUDIO_ADPCM_BYTES + 3 <= APP_MIN_MTU, "chunk audio harus muat dalam MTU minimum");

namespace audio {

static i2s_chan_handle_t s_rx = nullptr;
static QueueHandle_t s_q = nullptr;
static std::atomic<bool> s_enabled{false}, s_muted{false};
static std::atomic<uint32_t> s_overruns{0}, s_readErr{0};

static int32_t s_raw[APP_AUDIO_CHUNK_SAMPLES];     // 320 x 32 bit = 1280 B (statis, tidak di stack)
static int16_t s_pcm[APP_AUDIO_CHUNK_SAMPLES];

static void putU16(uint8_t* p, uint16_t v) { p[0] = (uint8_t)(v & 0xFF); p[1] = (uint8_t)(v >> 8); }

static void audioTask(void*) {
  bool running = false;
  DcBlocker dc;
  adpcm::State enc;
  uint16_t seq = 0;
  uint8_t discard = 0;
  bool first = true, pendingOverrun = false;

  for (;;) {
    if (!s_enabled.load()) {
      if (running) { i2s_channel_disable(s_rx); running = false; }
      vTaskDelay(pdMS_TO_TICKS(20));
      continue;
    }
    if (!running) {
      if (i2s_channel_enable(s_rx) != ESP_OK) { vTaskDelay(pdMS_TO_TICKS(100)); continue; }
      running = true; dc = DcBlocker(); enc = adpcm::State(); seq = 0; discard = MIC_STARTUP_DISCARD; first = true;
      Serial.println("[AUDIO] mic ON");
    }

    size_t got = 0;
    esp_err_t e = i2s_channel_read(s_rx, s_raw, sizeof(s_raw), &got, 100);
    if (e != ESP_OK || got != sizeof(s_raw)) { s_readErr++; continue; }

    bool clipped = false;
    convert_block(s_raw, APP_AUDIO_CHUNK_SAMPLES, MIC_GAIN_SHIFT, dc, s_pcm, clipped);   // DC blocker tetap berjalan saat mute
    if (discard > 0) { discard--; continue; }

    bool muted = playback::micMuted(millis());
    s_muted.store(muted);

    AudioChunk c;
    uint8_t flags = 0;
    if (muted) flags |= AUF_MUTED;
    if (clipped && !muted) flags |= AUF_CLIPPED;
    if (pendingOverrun) { flags |= AUF_OVERRUN; pendingOverrun = false; }
    if (first) { flags |= AUF_START; first = false; }

    // Header berisi status dekoder AWAL chunk -> setiap chunk dapat didekode sendiri
    putU16(&c.data[0], seq++);
    c.data[2] = flags;
    c.data[3] = enc.index;
    putU16(&c.data[4], (uint16_t)enc.predictor);
    if (muted) {
      c.len = sizeof(AudioChunkHdr);                                            // tanpa data: aplikasi anggap hening 20 ms
    } else {
      adpcm::encodeBlock(enc, s_pcm, APP_AUDIO_CHUNK_SAMPLES, &c.data[sizeof(AudioChunkHdr)]);
      c.len = sizeof(AudioChunkHdr) + APP_AUDIO_ADPCM_BYTES;
    }

    if (xQueueSend(s_q, &c, 0) != pdTRUE) {                                     // penuh: buang yang paling lama
      AudioChunk old;
      xQueueReceive(s_q, &old, 0);
      s_overruns++; pendingOverrun = true;
      xQueueSend(s_q, &c, 0);
    }
  }
}

bool begin() {
  s_q = xQueueCreate(AUDIO_QUEUE_LEN, sizeof(AudioChunk));
  if (!s_q) { Serial.println("[AUDIO] ERROR: gagal membuat queue"); return false; }

  i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
  chan_cfg.dma_desc_num = 6;
  chan_cfg.dma_frame_num = APP_AUDIO_CHUNK_SAMPLES;
  esp_err_t e = i2s_new_channel(&chan_cfg, nullptr, &s_rx);
  if (e != ESP_OK) { Serial.printf("[AUDIO] ERROR i2s_new_channel: %s\n", esp_err_to_name(e)); return false; }

  i2s_std_config_t cfg = {};
  cfg.clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(APP_AUDIO_RATE_HZ);
  cfg.slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO);
  cfg.slot_cfg.slot_mask = I2S_STD_SLOT_LEFT;                                   // INMP441 L/R -> GND = kiri
  cfg.gpio_cfg.mclk = I2S_GPIO_UNUSED;
  cfg.gpio_cfg.bclk = (gpio_num_t)PIN_I2S_BCLK;
  cfg.gpio_cfg.ws = (gpio_num_t)PIN_I2S_WS;
  cfg.gpio_cfg.dout = I2S_GPIO_UNUSED;
  cfg.gpio_cfg.din = (gpio_num_t)PIN_I2S_DIN;
  e = i2s_channel_init_std_mode(s_rx, &cfg);
  if (e != ESP_OK) { Serial.printf("[AUDIO] ERROR init_std_mode: %s\n", esp_err_to_name(e)); return false; }

  if (xTaskCreate(audioTask, "audio", AUDIO_TASK_STACK, nullptr, AUDIO_TASK_PRIO, nullptr) != pdPASS) {
    Serial.println("[AUDIO] ERROR: gagal membuat task");
    return false;
  }
  Serial.printf("[AUDIO] siap: %u Hz mono, chunk %u ms, gain x%d\n", APP_AUDIO_RATE_HZ, APP_AUDIO_CHUNK_MS, 1 << MIC_GAIN_SHIFT);
  return true;
}

void setEnabled(bool on) { s_enabled.store(on); if (!on) s_muted.store(false); }
bool enabled() { return s_enabled.load(); }
bool popChunk(AudioChunk& c) { return s_q && xQueueReceive(s_q, &c, 0) == pdTRUE; }
void flush() { AudioChunk c; while (s_q && xQueueReceive(s_q, &c, 0) == pdTRUE) {} }
bool muted() { return s_muted.load(); }
uint32_t overruns() { return s_overruns.load(); }
uint32_t readErrors() { return s_readErr.load(); }

}  // namespace audio
