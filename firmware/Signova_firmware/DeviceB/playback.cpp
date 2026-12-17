#include "playback.h"
#include "config.h"
#include "dfplayer_proto.h"
#include <atomic>

namespace playback {

struct PbCmd { uint8_t kind; uint8_t n; uint8_t replace; uint8_t vol; uint16_t ids[APP_MAX_PLAYLIST]; };
enum : uint8_t { K_PLAY = 1, K_STOP = 2, K_VOLUME = 3 };

static QueueHandle_t s_cmdQ = nullptr, s_evQ = nullptr;
static std::atomic<bool> s_active{false};
static std::atomic<uint8_t> s_queued{0}, s_volume{DFP_DEFAULT_VOLUME};
static std::atomic<uint16_t> s_current{0}, s_fileCount{0};
static std::atomic<uint32_t> s_lastEndMs{0};
static std::atomic<bool> s_everPlayed{false};

static void dfpSend(uint8_t cmd, uint16_t param) {
  uint8_t f[10];
  dfp_build(f, cmd, param, false);
  Serial1.write(f, sizeof(f));
}

struct RealIO : PlayerIO {
  bool busyLow() override { return digitalRead(PIN_DFP_BUSY) == LOW; }
  void sendPlay(uint16_t track) override { dfpSend(DFP_CMD_PLAY_MP3, track); }   // /MP3/NNNN.mp3
  void sendStop() override { dfpSend(DFP_CMD_STOP, 0); }
};

static void pollUart(DfpParser& parser, PlaybackFsm& fsm) {
  DfpMsg m;
  while (Serial1.available()) {
    if (!parser.feed((uint8_t)Serial1.read(), m)) continue;
    if (m.cmd == DFP_FB_FINISHED) fsm.onFinishedFrame();
    else if (m.cmd == DFP_FB_ERROR) {
      // Hanya error yang membatalkan item berjalan: indeks di luar rentang / trek tidak ditemukan
      if (m.param == DFP_ERR_RAW_OUT_OF_RANGE || m.param == DFP_ERR_RAW_NOT_FOUND) fsm.onDfpError((uint8_t)m.param);
      else Serial.printf("[DFP] error dari modul, kode=%u\n", m.param);
    } else if (m.cmd == DFP_FB_TF_FILES) s_fileCount.store(m.param);
  }
}

static void playbackTask(void*) {
  Serial1.begin(DFP_BAUD, SERIAL_8N1, PIN_DFP_RX, PIN_DFP_TX);
  pinMode(PIN_DFP_BUSY, INPUT_PULLUP);

  static RealIO io;
  PbConfig cfg;
  cfg.useBusyPin = DFP_USE_BUSY_PIN;
  static PlaybackFsm fsm(io, cfg);
  static DfpParser parser;

  // Inisialisasi: tunggu modul siap, atur volume, tanya jumlah file kartu (tanpa memilih sumber: modul memilih TF otomatis)
  vTaskDelay(pdMS_TO_TICKS(DFP_BOOT_WAIT_MS));
  dfpSend(DFP_CMD_VOLUME, s_volume.load());
  vTaskDelay(pdMS_TO_TICKS(100));
  dfpSend(DFP_CMD_QUERY_TF_FILES, 0);
  uint32_t t0 = millis();
  while (millis() - t0 < 1000 && s_fileCount.load() == 0) { pollUart(parser, fsm); vTaskDelay(pdMS_TO_TICKS(10)); }
  if (s_fileCount.load() == 0) Serial.println("[DFP] WARN: modul tidak menjawab query jumlah file (kabel/kartu/klon?). Tetap dicoba memutar.");
  else Serial.printf("[DFP] kartu TF: %u file\n", s_fileCount.load());

  bool wasActive = false;
  for (;;) {
    PbCmd c;
    while (xQueueReceive(s_cmdQ, &c, 0) == pdTRUE) {
      uint32_t now = millis();
      if (c.kind == K_PLAY) {
        uint8_t acc = fsm.enqueue(c.ids, c.n, c.replace != 0, now);
        if (acc < c.n) Serial.printf("[DFP] antrean penuh, %u ID dibuang\n", c.n - acc);
      } else if (c.kind == K_STOP) fsm.stop(now);
      else if (c.kind == K_VOLUME) { s_volume.store(c.vol); dfpSend(DFP_CMD_VOLUME, c.vol); }
    }
    pollUart(parser, fsm);
    uint32_t now = millis();
    fsm.tick(now);

    PbEvent ev;
    while (fsm.popEvent(ev)) xQueueSend(s_evQ, &ev, 0);

    bool act = fsm.active();
    s_active.store(act);
    s_queued.store(fsm.queued());
    s_current.store(fsm.current());
    if (wasActive && !act) s_lastEndMs.store(now);
    if (act) s_everPlayed.store(true);
    wasActive = act;
    vTaskDelay(pdMS_TO_TICKS(5));
  }
}

bool begin() {
  s_cmdQ = xQueueCreate(4, sizeof(PbCmd));
  s_evQ = xQueueCreate(16, sizeof(PbEvent));
  if (!s_cmdQ || !s_evQ) { Serial.println("[DFP] ERROR: gagal membuat queue"); return false; }
  if (xTaskCreate(playbackTask, "playback", PLAYBACK_TASK_STACK, nullptr, PLAYBACK_TASK_PRIO, nullptr) != pdPASS) {
    Serial.println("[DFP] ERROR: gagal membuat task");
    return false;
  }
  return true;
}

bool play(const uint16_t* ids, uint8_t n, bool replace) {
  if (!s_cmdQ || n == 0 || n > APP_MAX_PLAYLIST) return false;
  PbCmd c = {};
  c.kind = K_PLAY; c.n = n; c.replace = replace ? 1 : 0;
  memcpy(c.ids, ids, n * sizeof(uint16_t));
  return xQueueSend(s_cmdQ, &c, 0) == pdTRUE;
}
void stopAll() { PbCmd c = {}; c.kind = K_STOP; if (s_cmdQ) xQueueSend(s_cmdQ, &c, 0); }
void setVolume(uint8_t v) { PbCmd c = {}; c.kind = K_VOLUME; c.vol = v > APP_VOLUME_MAX ? APP_VOLUME_MAX : v; if (s_cmdQ) xQueueSend(s_cmdQ, &c, 0); }
bool popEvent(PbEvent& e) { return s_evQ && xQueueReceive(s_evQ, &e, 0) == pdTRUE; }
bool active() { return s_active.load(); }
uint8_t queued() { return s_queued.load(); }
uint16_t current() { return s_current.load(); }
uint8_t volume() { return s_volume.load(); }
uint16_t fileCount() { return s_fileCount.load(); }
bool micMuted(uint32_t nowMs) {
  if (s_active.load()) return true;
  return s_everPlayed.load() && (uint32_t)(nowMs - s_lastEndMs.load()) < MIC_MUTE_TAIL_MS;
}

}  // namespace playback
