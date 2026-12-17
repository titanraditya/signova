#include "local_sensors.h"
#include "config.h"
#include "sensor_manager.h"
#include "frame_batcher.h"
#include "i2c_bus.h"
#include <atomic>

namespace localsensors {

struct Cmd { uint8_t kind; uint8_t stream; uint32_t firstDue; };
enum : uint8_t { K_START = 1, K_STOP = 2 };

static QueueHandle_t s_cmdQ = nullptr, s_noteQ = nullptr;
static std::atomic<uint8_t> s_mask{0};
static std::atomic<bool> s_streaming{false}, s_scan{false};
static std::atomic<uint32_t> s_skipped{0}, s_lockTO{0}, s_readMax{0}, s_noteDrop{0};

static SensorManager s_mgr;
static FrameBatcher s_batch(SRC_B, LOCAL_FRAMES_PER_NOTE, (uint8_t)((1u << NUM_FINGERS) - 1));

static void pushNotes(const SensNote* notes, int n) {
  for (int i = 0; i < n; i++) {
    if (xQueueSend(s_noteQ, &notes[i], 0) != pdTRUE) {          // penuh: buang yang paling lama
      SensNote old;
      xQueueReceive(s_noteQ, &old, 0);
      s_noteDrop++;
      xQueueSend(s_noteQ, &notes[i], 0);
    }
  }
}

static void sensorTask(void*) {
  bool streaming = false;
  uint32_t nextDue = 0, slot = 0, lastSvc = 0;
  static SensorFrame f;
  static SensNote out[2];

  for (;;) {
    Cmd c;
    while (xQueueReceive(s_cmdQ, &c, 0) == pdTRUE) {
      if (c.kind == K_START) {
        s_batch.reset(c.stream); slot = 0; nextDue = c.firstDue;
        s_skipped.store(0); s_lockTO.store(0); s_readMax.store(0);
        streaming = true; s_streaming.store(true);
        Serial.printf("[LSENS] START stream=%u\n", c.stream);
      } else {
        if (streaming) {
          int n = s_batch.flush(out); pushNotes(out, n);
          Serial.printf("[LSENS] STOP frames=%lu skipped=%lu\n", (unsigned long)slot, (unsigned long)s_skipped.load());
        }
        streaming = false; s_streaming.store(false);
      }
    }

    if (!streaming) {                                            // idle: probe kesehatan, pulihkan sensor, scan atas permintaan
      uint32_t now = millis();
      if (s_scan.exchange(false)) { if (i2cbus::lock(200)) { s_mgr.scanChannels(Serial); i2cbus::unlock(); } }
      if (now - lastSvc >= 50) {
        lastSvc = now;
        if (i2cbus::lock(20)) { s_mgr.service(); i2cbus::unlock(); }
        s_mask.store(s_mgr.stateMask());
      }
      vTaskDelay(pdMS_TO_TICKS(20));
      continue;
    }

    // Streaming: tidur sampai ~1,5 ms sebelum jadwal, sisanya busy-wait agar jitter kecil
    int32_t rem = (int32_t)(nextDue - micros());
    if (rem > 1500) { vTaskDelay(1); continue; }
    while ((int32_t)(nextDue - micros()) > 0) {}

    uint32_t now = micros();
    int32_t late = (int32_t)(now - nextDue);
    if (late >= (int32_t)SAMPLE_PERIOD_US) {                     // terlambat >= 1 periode: lompati slot (index tetap selaras waktu)
      uint32_t skip = (uint32_t)late / SAMPLE_PERIOD_US;
      nextDue += skip * SAMPLE_PERIOD_US; slot += skip; s_skipped.fetch_add(skip);
    }

    if (i2cbus::lock(I2C_LOCK_TIMEOUT_MS)) {
      s_mgr.readFrame(f, slot, now);
      i2cbus::unlock();
    } else {                                                     // bus dipegang pihak lain: frame ditandai tidak valid, bukan ditunda
      s_lockTO++;
      memset(&f, 0, sizeof(f)); f.index = slot; f.t_us = now; f.ok_mask = 0;
    }
    uint32_t dur = micros() - now;
    if (dur > s_readMax.load()) s_readMax.store(dur);

    int n = s_batch.add(f.index, f.ok_mask, f.v, out);
    pushNotes(out, n);
    s_mask.store(s_mgr.stateMask());
    slot++; nextDue += SAMPLE_PERIOD_US;
  }
}

bool begin() {
  s_cmdQ = xQueueCreate(4, sizeof(Cmd));
  s_noteQ = xQueueCreate(LOCAL_NOTE_QUEUE_LEN, sizeof(SensNote));
  if (!s_cmdQ || !s_noteQ) { Serial.println("[LSENS] ERROR: gagal membuat queue"); return false; }
  uint8_t found = 0;
  if (i2cbus::lock(200)) { found = s_mgr.begin(); i2cbus::unlock(); }
  Serial.printf("[LSENS] %u/%u sensor lokal terdeteksi%s\n", found, NUM_FINGERS, found < NUM_FINGERS ? " (cek wiring / FINGER_TCA_CH, perintah 'c' = scan)" : "");
  if (xTaskCreate(sensorTask, "lsensor", SENSOR_TASK_STACK, nullptr, SENSOR_TASK_PRIO, nullptr) != pdPASS) {
    Serial.println("[LSENS] ERROR: gagal membuat task");
    return false;
  }
  return true;
}

void start(uint8_t streamId, uint32_t firstDueUs) { Cmd c = {K_START, streamId, firstDueUs}; if (s_cmdQ) xQueueSend(s_cmdQ, &c, 0); }
void stop() { Cmd c = {K_STOP, 0, 0}; if (s_cmdQ) xQueueSend(s_cmdQ, &c, 0); }
bool popNote(SensNote& n) { return s_noteQ && xQueueReceive(s_noteQ, &n, 0) == pdTRUE; }
void flush() { SensNote n; while (s_noteQ && xQueueReceive(s_noteQ, &n, 0) == pdTRUE) {} }
uint8_t okMask() { return s_mask.load(); }
bool streaming() { return s_streaming.load(); }
void requestScan() { s_scan.store(true); }
uint32_t skippedSlots() { return s_skipped.load(); }
uint32_t lockTimeouts() { return s_lockTO.load(); }
uint32_t readMaxUs() { return s_readMax.load(); }
uint32_t noteDrops() { return s_noteDrop.load(); }

}  // namespace localsensors
