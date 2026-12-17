// Signova Device A - Tahap 3: sensor 5x MPU6050 -> ESP-NOW ke Device B
// Board: XIAO_ESP32S3, Arduino-ESP32 core 3.1.1. USB CDC On Boot: Enabled.
// Device A TIDAK mengirim data sensor sampai Device B mengirim CMD_START.
// Serial: p = toggle cetak frame lokal, r = reset counter, c = scan I2C (hanya saat idle), h = bantuan
#include "config.h"
#include "protocol.h"
#include "sensor_manager.h"
#include "espnow_manager.h"

static_assert(NUM_FINGERS == PROTO_FINGERS, "NUM_FINGERS harus sama dengan PROTO_FINGERS");
static_assert(sizeof(SensorFrame::v) == sizeof(FramePayload), "layout frame tidak cocok dengan protokol");
3
static constexpr uint8_t ALL_MASK = (1u << NUM_FINGERS) - 1;

static SensorManager sensors;
static SensorFrame   frame;

// ----- state stream -----
static bool     streaming = false;
static uint8_t  streamId = 0, framesPerPkt = DEFAULT_FRAMES_PER_PKT, lastCmdSeq = 0;
static uint32_t slotIndex = 0, nextDueUs = 0;
static bool     printFrames = false;

// ----- batch paket -----
static SensorPacket pkt;
static uint8_t  batchCount = 0, batchMask = ALL_MASK;
static uint32_t batchStartIdx = 0, batchT0 = 0, txFailSeen = 0;
static uint32_t pktsSent = 0;

// ----- statistik -----
struct WindowStats {
  uint32_t frames = 0, readMin = UINT32_MAX, readMax = 0;
  uint64_t readSum = 0;
  int32_t  jitterMax = 0;
};
static WindowStats win;
static uint32_t skippedTotal = 0, lastStatMs = 0, lastHbMs = 0, lastIdleMs = 0, hbSent = 0;

// ================= pengiriman =================
static void flushBatch() {
  if (batchCount == 0) return;
  uint32_t txFail = espnow::txFailTotal();
  uint8_t flags = 0;
  if (batchMask != ALL_MASK)         flags |= FLAG_SENSOR_FAULT;
  if (txFail != txFailSeen)          flags |= FLAG_TX_FAIL_SINCE_LAST;
  if (batchCount < framesPerPkt)     flags |= FLAG_PARTIAL_BATCH;
  txFailSeen = txFail;

  pkt.h.ver = PROTO_VER;
  pkt.h.type = MSG_SENSOR_DATA;
  pkt.h.stream_id = streamId;
  pkt.h.flags = flags;
  pkt.h.n_frames = batchCount;
  pkt.h.ok_mask = batchMask;
  pkt.h.frame_index = batchStartIdx;
  pkt.h.t_us = batchT0;
  pkt.h.tx_drop = (uint16_t)txFail;

  size_t len = sizeof(PktHeader) + (size_t)batchCount * sizeof(FramePayload);
  espnow::send(&pkt, len);
  pktsSent++;
  batchCount = 0;
  batchMask = ALL_MASK;
}

static void addFrame(const SensorFrame& f) {
  // Jika ada slot terlewat, frame tidak berurutan -> tutup paket lama dulu
  if (batchCount > 0 && f.index != batchStartIdx + batchCount) flushBatch();
  if (batchCount == 0) { batchStartIdx = f.index; batchT0 = f.t_us; }
  memcpy(&pkt.f[batchCount], f.v, sizeof(FramePayload));
  batchMask &= f.ok_mask;
  batchCount++;
  if (batchCount >= framesPerPkt) flushBatch();
}

static void sendHeartbeat() {
  HeartbeatPkt hb = {};
  hb.ver = PROTO_VER; hb.type = MSG_HEARTBEAT;
  hb.state = streaming ? DEV_STREAMING : DEV_IDLE;
  hb.stream_id = streamId;
  hb.ok_mask = sensors.stateMask();
  hb.last_cmd_seq = lastCmdSeq;
  hb.tx_drop = (uint16_t)espnow::txFailTotal();
  hb.uptime_ms = millis();
  espnow::send(&hb, sizeof(hb));
  hbSent++;
}

static void sendAck(const CmdPkt& c, uint8_t status) {
  AckPkt a = {};
  a.ver = PROTO_VER; a.type = MSG_ACK;
  a.cmd = c.cmd; a.cmd_seq = c.cmd_seq; a.status = status;
  a.stream_id = streamId;
  a.ok_mask = sensors.stateMask();
  espnow::send(&a, sizeof(a));
}

// ================= kontrol stream =================
static void startStream(const CmdPkt& c) {
  batchCount = 0; batchMask = ALL_MASK;
  streamId = c.stream_id;
  framesPerPkt = c.n_frames;
  slotIndex = 0;
  skippedTotal = 0;
  win = WindowStats();
  pktsSent = 0;
  streaming = true;
  nextDueUs = micros() + SAMPLE_PERIOD_US;
  lastStatMs = millis();
  Serial.printf("[STREAM] START id=%u frames/pkt=%u rate=%u Hz\n", streamId, framesPerPkt, c.rate_hz);
}

static void stopStream(const char* why) {
  if (!streaming) return;
  flushBatch();                       // kirim sisa frame (ditandai PARTIAL)
  streaming = false;
  Serial.printf("[STREAM] STOP (%s) id=%u frames=%lu pkts=%lu\n", why, streamId,
                (unsigned long)slotIndex, (unsigned long)pktsSent);
}

static void handleCmd(const uint8_t* d, uint8_t len) {
  if (len < sizeof(CmdPkt)) return;
  CmdPkt c;
  memcpy(&c, d, sizeof(c));
  uint8_t st = ACK_OK;
  switch (c.cmd) {
    case CMD_START:
      if (c.rate_hz != SAMPLE_RATE_HZ || c.n_frames < 1 || c.n_frames > MAX_FRAMES_PER_PKT) { st = ACK_BAD_PARAM; break; }
      if (!(streaming && streamId == c.stream_id)) startStream(c);   // idempoten: START ulang dengan id sama hanya di-ACK
      break;
    case CMD_STOP:
      stopStream("perintah B");                                       // idempoten
      break;
    default:
      st = ACK_BAD_PARAM;
  }
  lastCmdSeq = c.cmd_seq;
  sendAck(c, st);
  if (st != ACK_OK) Serial.printf("[CMD] param ditolak cmd=%u rate=%u n=%u\n", c.cmd, c.rate_hz, c.n_frames);
}

// ================= sampling =================
static void printFrame(const SensorFrame& f) {
  char buf[360];
  int n = snprintf(buf, sizeof(buf), "F,%lu,%lu,0x%02X", (unsigned long)f.index, (unsigned long)f.t_us, f.ok_mask);
  for (uint8_t i = 0; i < NUM_FINGERS && n > 0 && n < (int)sizeof(buf) - 8; i++)
    for (uint8_t k = 0; k < 6 && n < (int)sizeof(buf) - 8; k++)
      n += snprintf(buf + n, sizeof(buf) - n, ",%d", f.v[i][k]);
  Serial.println(buf);
}

static void sampleStep() {
  uint32_t now = micros();
  int32_t late = (int32_t)(now - nextDueUs);
  if (late < 0) return;

  if (late >= (int32_t)SAMPLE_PERIOD_US) {            // terlambat >= 1 periode: lompati slot
    uint32_t skip = (uint32_t)late / SAMPLE_PERIOD_US;
    nextDueUs += skip * SAMPLE_PERIOD_US;
    slotIndex += skip;
    skippedTotal += skip;
    late = (int32_t)(now - nextDueUs);
  }

  sensors.readFrame(frame, slotIndex, now);
  uint32_t dur = micros() - now;
  win.frames++; win.readSum += dur;
  if (dur < win.readMin) win.readMin = dur;
  if (dur > win.readMax) win.readMax = dur;
  if (late > win.jitterMax) win.jitterMax = late;

  addFrame(frame);
  if (printFrames && (slotIndex % PRINT_EVERY_N_FRAMES) == 0) printFrame(frame);

  slotIndex++;
  nextDueUs += SAMPLE_PERIOD_US;
}

// ================= status / serial =================
static void printStats() {
  uint32_t avg = win.frames ? (uint32_t)(win.readSum / win.frames) : 0;
  Serial.printf("[STAT] id=%u slot=%lu pkts=%lu skipped=%lu read_us=%lu/%lu/%lu jitter_max_us=%ld | tx cbOk=%lu cbFail=%lu callFail=%lu | busRecov=%lu\n",
                streamId, (unsigned long)slotIndex, (unsigned long)pktsSent, (unsigned long)skippedTotal,
                (unsigned long)(win.frames ? win.readMin : 0), (unsigned long)avg, (unsigned long)win.readMax,
                (long)win.jitterMax, (unsigned long)espnow::txCbOk(), (unsigned long)espnow::txCbFail(),
                (unsigned long)espnow::txCallFail(), (unsigned long)sensors.busRecoveries());
  Serial.print("       ");
  for (uint8_t i = 0; i < NUM_FINGERS; i++) {
    const SensorHealth& h = sensors.health(i);
    const char* s = h.state == SensorState::OK ? "OK" : (h.state == SensorState::WARMUP ? "WARM" : "DOWN");
    Serial.printf("F%u=%s(ok%lu/fail%lu) ", i + 1, s, (unsigned long)h.ok, (unsigned long)h.fail);
  }
  Serial.println();
  win = WindowStats();
}

static void handleSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == 'p') { printFrames = !printFrames; Serial.printf("[CMD] print frame = %d\n", printFrames); }
    else if (c == 'r') { sensors.resetCounters(); win = WindowStats(); skippedTotal = 0; Serial.println("[CMD] counter sensor direset"); }
    else if (c == 'c') {
      if (streaming) Serial.println("[CMD] scan ditolak: sedang streaming");
      else sensors.scanChannels(Serial);
    }
    else if (c == 'h') Serial.println("[CMD] p=print frame, r=reset, c=scan I2C (idle), h=bantuan");
  }
}

void setup() {
  Serial.begin(115200);
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 2000) delay(10);
  Serial.println("\n[BOOT] Signova Device A - Tahap 3");

  uint8_t found = sensors.begin();
  Serial.printf("[BOOT] %u/%u sensor terdeteksi\n", found, NUM_FINGERS);
  if (found < NUM_FINGERS) Serial.println("[BOOT] WARN: sensor tidak lengkap (ok_mask akan menandai)");

  if (!espnow::begin()) {
    Serial.println("[BOOT] FATAL: ESP-NOW gagal init. Berhenti.");
    while (true) delay(1000);
  }
  Serial.println("[BOOT] menunggu CMD_START dari Device B");
  lastIdleMs = lastStatMs = millis();
  lastHbMs = millis() - HEARTBEAT_INTERVAL_MS;   // heartbeat pertama langsung (B cepat tahu A hidup lagi)
}

void loop() {
  uint32_t nowMs = millis();

  espnow::RxMsg m;
  while (espnow::popRx(m)) handleCmd(m.data, m.len);

  if (streaming && (uint32_t)(nowMs - espnow::lastRxMs()) > A_LINK_TIMEOUT_MS) stopStream("B tidak terdengar");

  if (streaming) sampleStep();
  else sensors.service();

  if (nowMs - lastHbMs >= HEARTBEAT_INTERVAL_MS) { lastHbMs = nowMs; sendHeartbeat(); }

  handleSerial();

  if (streaming) {
    if (nowMs - lastStatMs >= STAT_INTERVAL_MS) { lastStatMs += STAT_INTERVAL_MS; printStats(); }
  } else if (nowMs - lastIdleMs >= IDLE_STATUS_MS) {
    lastIdleMs = nowMs;
    uint32_t rx = espnow::lastRxMs();
    Serial.printf("[IDLE] sensors=0x%02X hb_sent=%lu lastRxB=%s%lu ms lalu | tx cbOk=%lu cbFail=%lu callFail=%lu | rxBadMac=%lu rxBadFmt=%lu\n",
                  sensors.stateMask(), (unsigned long)hbSent, rx ? "" : "belum pernah/", (unsigned long)(rx ? nowMs - rx : 0),
                  (unsigned long)espnow::txCbOk(), (unsigned long)espnow::txCbFail(),
                  (unsigned long)espnow::txCallFail(), (unsigned long)espnow::rxBadMac(), (unsigned long)espnow::rxBadFmt());
  }
}
