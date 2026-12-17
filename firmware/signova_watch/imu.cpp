#include "imu.h"
#include "config.h"
#include "i2c_bus.h"
#include "imu_backend.h"
#include "acc_cal.h"
#if IS_3ESP && !IS_NODE
#include "nodes.h"
#endif
#include <atomic>

namespace imu {

using namespace sq;
constexpr uint8_t N = proto::N_SENSORS;

enum class SState : uint8_t { DOWN, UP };
struct SensorRt {
  SState state = SState::DOWN;
  uint8_t failStreak = 0;
  uint32_t lastTryMs = 0;
  float bias[3] = {0, 0, 0};       // chip axes, rad/s (software subtraction, Mahony mode)
  Mahony fusion;
  StillWindow calWin, autoWin;
  bool resetFlag = false;          // re-initialised since the last frame
  bool relKnown = false;           // relToPalm valid (fingers only)
  Quat relToPalm = {1, 0, 0, 0};   // last q_palm^-1 * q_finger, to re-seed after a reconnect
  bool needsSeed = false;          // re-initialised: seed heading from the other sensors
  Quat q = {1, 0, 0, 0};           // contract axes, body -> world
  bool qValid = false;
  Vec3 acc = {0, 0, 0}, gyro = {0, 0, 0};   // contract axes
  Vec3 rawAccChip = {0, 0, 0};             // uncalibrated accelerometer, chip axes (for calibration)
  float gyroNorm = 0;                      // |gyro| rad/s (stillness check during calibration)
  uint32_t lastOkMs = 0;                   // left 3 ESP node sensor: last valid sample
  bool everUp = false;                     // left 3 ESP node sensor: has been UP since boot
};

static SensorRt s_s[N];
static QueueHandle_t s_frames = nullptr, s_cal = nullptr;
struct CalMsg { uint8_t result, used, stillMask; float stdDps[proto::N_SENSORS], halfDps[proto::N_SENSORS],
                accDeg[proto::N_SENSORS], accSpan[proto::N_SENSORS]; };
static CalMsg s_lastCal = {};
static TaskHandle_t s_task = nullptr;
static portMUX_TYPE s_mux = portMUX_INITIALIZER_UNLOCKED;

static std::atomic<bool> s_calRequest{false}, s_calActive{false}, s_biasOk{false};
static std::atomic<uint8_t> s_okMask{0}, s_bootMask{0};
static std::atomic<uint32_t> s_overruns{0}, s_framesDropped{0}, s_reinits{0};
static uint8_t s_bootTriesLeft = GYRO_CAL_BOOT_TRIES;
static uint16_t s_calTarget = 0, s_calCount = 0;
static uint16_t s_seq = 0;
static uint8_t s_sampleInFrame = 0;
static const uint16_t AUTO_WIN = (uint16_t)(GYRO_CAL_SECONDS * SAMPLE_RATE_HZ);
static const char* const NAMES[N] = {"palm", "thumb", "index", "middle", "ring", "pinky"};

#if IS_3ESP && !IS_NODE
// Left 3 ESP hub: short history of every sensor's fused state, keyed by the sample time on the hub clock.
// Node samples arrive 5-30 ms late over BLE; frames are built for T = now - NODE_FRAME_DELAY_MS, with each
// sensor interpolated to T, so palm and fingers in one frame always describe the same instant.
struct HistEntry { uint32_t t; Quat q; Vec3 gyro, acc; };
constexpr uint8_t HIST_N = (uint8_t)(NODE_FRAME_DELAY_MS / 10 + 24);   // delay + 240 ms margin at 100 Hz
static HistEntry s_hist[N][HIST_N];
static uint8_t s_histHead[N] = {}, s_histCount[N] = {};
static std::atomic<uint32_t> s_lateFrames{0}, s_nodeFrames{0};   // node sensor newer sample not there yet at T

static void histClear(uint8_t i) { s_histCount[i] = 0; }
static void histPush(uint8_t i, uint32_t t, const Quat& q, const Vec3& g, const Vec3& a) {
  if (s_histCount[i] && (int32_t)(t - s_hist[i][s_histHead[i]].t) <= 0) return;   // keep time order
  s_histHead[i] = (uint8_t)((s_histHead[i] + 1) % HIST_N);
  s_hist[i][s_histHead[i]] = HistEntry{t, q, g, a};
  if (s_histCount[i] < HIST_N) s_histCount[i]++;
}
// State of sensor i at time T: interpolated between the samples around T; the newest sample if T is later
// (node packet still in flight: hold), the oldest if T is earlier. False = no history.
static bool histAt(uint8_t i, uint32_t T, Quat& q, Vec3& g, Vec3& a, bool* late = nullptr) {
  uint8_t n = s_histCount[i];
  if (!n) return false;
  uint8_t idx = s_histHead[i];
  const HistEntry* newer = nullptr;
  for (uint8_t k = 0; k < n; k++) {
    const HistEntry& e = s_hist[i][idx];
    if ((int32_t)(e.t - T) <= 0) {
      if (!newer) {   // T is later than the newest sample: hold it (late if more than one sample period)
        // late = BLE latency beyond the frame delay; >= 150 ms behind is an outage (node gone), not lateness
        const int32_t lag = (int32_t)(T - e.t);
        if (late) *late = lag > (int32_t)(1000000 / SAMPLE_RATE_HZ) && lag < 150000;
        q = e.q; g = e.gyro; a = e.acc;
        return true;
      }
      float f = (float)(uint32_t)(T - e.t) / (float)(uint32_t)(newer->t - e.t);
      q = nlerp(e.q, newer->q, f);
      g = add(e.gyro, scale(sub(newer->gyro, e.gyro), f));
      a = add(e.acc, scale(sub(newer->acc, e.acc), f));
      return true;
    }
    newer = &e;
    idx = (uint8_t)((idx + HIST_N - 1) % HIST_N);
  }
  q = newer->q; g = newer->gyro; a = newer->acc;   // T older than the whole history
  return true;
}
#endif

#if defined(CONFIG_FREERTOS_UNICORE) && CONFIG_FREERTOS_UNICORE
static constexpr int SENSOR_CORE = 0;   // ESP32-C3 (left 3 ESP): single core
#else
static constexpr int SENSOR_CORE = 1;
#endif

// ----------------------------------------------------------------- calibration
static bool isStill(const StillWindow& w) {
  return w.still(GYRO_STILL_STD, GYRO_STILL_HALF_DIFF, GYRO_STILL_ACC_ANGLE);
}

static void startCal() {
  s_calTarget = (uint16_t)(GYRO_CAL_SECONDS * SAMPLE_RATE_HZ);
  for (uint8_t i = 0; i < N; i++) s_s[i].calWin.clear(s_calTarget);
  s_calCount = 0;
  s_calActive = true;
}

static void applyBias(uint8_t i, Vec3 meanRaw, float alpha) {
  SensorRt& s = s_s[i];
  float m[3] = {meanRaw.x, meanRaw.y, meanRaw.z};
  if (backend::absorbsBias()) {
    // DMP: the chip already subtracts its offsets, so meanRaw is the remaining bias
    float d[3] = {alpha * m[0], alpha * m[1], alpha * m[2]};
    backend::applyBias(i, d);
  } else {
    for (int k = 0; k < 3; k++) s.bias[k] += alpha * (m[k] - s.bias[k]);
  }
}

static void finishCal() {
  s_calActive = false;
  uint8_t used = 0, stillMask = 0;
  bool allStill = true;
  CalMsg msg = {};
  for (uint8_t i = 0; i < N; i++) {
    const StillWindow& w = s_s[i].calWin;
    msg.stdDps[i] = w.n > 1 ? w.maxStd() * 57.2958f : -1;
    msg.halfDps[i] = w.n > w.half ? w.halfDiff() * 57.2958f : -1;
    msg.accDeg[i] = w.n > w.half ? w.accAngle() * 57.2958f : -1;
    msg.accSpan[i] = w.n ? w.accMax - w.accMin : -1;
    if (s_s[i].state != SState::UP || w.n < s_calTarget / 2) continue;
    used |= 1u << i;
    if (isStill(w)) stillMask |= 1u << i;
    else allStill = false;
  }
  uint8_t result;
  if (!used) result = proto::CAL_NO_SENSOR;
  else if (!allStill) result = proto::CAL_MOVED;
  else {
    for (uint8_t i = 0; i < N; i++)
      if (used & (1u << i)) applyBias(i, s_s[i].calWin.mean(), 1.0f);
    s_biasOk = true;
    result = proto::CAL_OK;
  }
  if (result == proto::CAL_MOVED && s_bootTriesLeft > 0) { s_bootTriesLeft--; startCal(); }
  else s_bootTriesLeft = 0;
  msg.result = result; msg.used = used; msg.stillMask = stillMask;
  if (xQueueSend(s_cal, &msg, 0) != pdTRUE) { CalMsg old; xQueueReceive(s_cal, &old, 0); xQueueSend(s_cal, &msg, 0); }
}

// ----------------------------------------------------------------- per-sample processing
static void process(uint8_t i, const backend::Sample& smpIn, float dt, uint32_t tUs) {
  (void)tUs;
  SensorRt& s = s_s[i];
  // accelerometer calibration of this physical sensor (by TCA channel), before anything else
  backend::Sample smp = smpIn;
  acccal::Cal cal;
  if (acccal::get(SENSOR_TCA_CH[i], cal))
    for (int k = 0; k < 3; k++) smp.acc[k] = (smpIn.acc[k] - cal.offset[k]) * cal.scale[k];
  Vec3 gRawChip = v3(smp.gyro[0], smp.gyro[1], smp.gyro[2]);
  Vec3 aChip = v3(smp.acc[0], smp.acc[1], smp.acc[2]);
  if (s_calActive) s.calWin.add(gRawChip, aChip, GYRO_STILL_ACC_TOL, GRAVITY);
  if (AUTO_BIAS_UPDATE && !s_calActive) {
    s.autoWin.add(gRawChip, aChip, GYRO_STILL_ACC_TOL, GRAVITY);
    if (s.autoWin.n >= AUTO_WIN) {
      if (isStill(s.autoWin)) applyBias(i, s.autoWin.mean(), AUTO_BIAS_ALPHA);
      s.autoWin.clear(AUTO_WIN);
    }
  }
  float g[3] = {smp.gyro[0] - s.bias[0], smp.gyro[1] - s.bias[1], smp.gyro[2] - s.bias[2]};
  Vec3 gyro = remap(AXIS_MAP[i], g);
  Vec3 acc = remap(AXIS_MAP[i], smp.acc);
  Quat q;
  bool valid;
  if (smp.hasQ) {   // DMP
    q = normalize(mul(smp.q, mapQuat(AXIS_MAP[i])));
    valid = true;
  } else {
    if (!s.fusion.initialized && s.needsSeed) {
      // Reconnected sensor: continue its heading from the last known pose relative to the palm,
      // so q_rel stays calibrated (otherwise its yaw would restart from an arbitrary value).
      s.needsSeed = false;
      const SensorRt& palm = s_s[0];
      Quat palmQ = palm.fusion.q;
#if IS_3ESP && !IS_NODE
      Vec3 g0, a0;   // palm at THIS sample's time (node samples are older than the palm's latest)
      if (i != 0 && !histAt(0, tUs, palmQ, g0, a0)) palmQ = palm.fusion.q;
#endif
      if (i != 0 && s.relKnown && palm.fusion.initialized)
        s.fusion.seed(seedHinge(mul(palmQ, s.relToPalm), qid(), acc));
      else if (i == 0)
        for (uint8_t j = 1; j < N; j++)
          if (s_s[j].relKnown && s_s[j].fusion.initialized && s_s[j].state == SState::UP) {
            s.fusion.seed(seedHinge(s_s[j].fusion.q, conj(s_s[j].relToPalm), acc));
            break;
          }
    }
    s.fusion.update(gyro, acc, dt);
    q = s.fusion.q;
    valid = s.fusion.initialized;
  }
#if IS_3ESP && !IS_NODE
  if (valid) histPush(i, tUs, q, gyro, acc);
#endif
  portENTER_CRITICAL(&s_mux);
  s.q = q; s.qValid = valid; s.acc = acc; s.gyro = gyro;
  s.rawAccChip = v3(smpIn.acc[0], smpIn.acc[1], smpIn.acc[2]);
  s.gyroNorm = norm(gyro);
  portEXIT_CRITICAL(&s_mux);
}

static void markReset(uint8_t i) {
  SensorRt& s = s_s[i];
  s.fusion.reset();
  s.fusion.p.kp = MAHONY_KP; s.fusion.p.kpStart = MAHONY_KP_START;
  s.fusion.p.accGate = MAHONY_ACC_GATE; s.fusion.p.g = GRAVITY;
  s.autoWin.clear(AUTO_WIN);
  s.resetFlag = true;
  s.qValid = false;
  s.needsSeed = true;
#if IS_3ESP && !IS_NODE
  histClear(i);
#endif
}

static void emitFrame(uint32_t tUs, uint8_t okNow) {
  proto::FramePkt p{};
  p.type = proto::PKT_FRAME;
  p.seq = s_seq++;
#if IS_3ESP && !IS_NODE
  const uint32_t T = tUs - NODE_FRAME_DELAY_MS * 1000u;   // all six sensors at this instant
  p.t_us = T;
#else
  p.t_us = tUs;
#endif
  uint8_t ok = 0, flags = 0;
  Vec3 palmGyro = s_s[0].gyro, palmAcc = s_s[0].acc;
  for (uint8_t i = 0; i < N; i++) {
    SensorRt& s = s_s[i];
    if ((okNow & (1u << i)) && s.qValid) {
      Quat q = s.q;
#if IS_3ESP && !IS_NODE
      Vec3 g, a;
      bool late = false;
      if (!histAt(i, T, q, g, a, &late)) continue;
      if (!backend::isLocal(i)) { s_nodeFrames++; if (late) s_lateFrames++; }
      if (i == 0) { palmGyro = g; palmAcc = a; }
#endif
      ok |= 1u << i;
      p.q[i][0] = qToI16(q.w); p.q[i][1] = qToI16(q.x);
      p.q[i][2] = qToI16(q.y); p.q[i][3] = qToI16(q.z);
    }
    if (s.resetFlag) { flags |= proto::FF_SENSOR_RESET; s.resetFlag = false; }
  }
  if (ok & 1u) {
    p.gyro[0] = toI16(palmGyro.x, proto::GYRO_UNITS);
    p.gyro[1] = toI16(palmGyro.y, proto::GYRO_UNITS);
    p.gyro[2] = toI16(palmGyro.z, proto::GYRO_UNITS);
    p.acc[0] = toI16(palmAcc.x, proto::ACC_UNITS);
    p.acc[1] = toI16(palmAcc.y, proto::ACC_UNITS);
    p.acc[2] = toI16(palmAcc.z, proto::ACC_UNITS);
  }
  if (s_biasOk) flags |= proto::FF_GYRO_BIAS_OK;
  if (FUSION_MODE == FUSION_MODE_DMP) flags |= proto::FF_FUSION_DMP;
  if (s_calActive) flags |= proto::FF_CALIBRATING;
  p.flags = flags;
  p.ok_mask = ok;
  if (xQueueSend(s_frames, &p, 0) != pdTRUE) {   // keep the newest
    proto::FramePkt old;
    xQueueReceive(s_frames, &old, 0);
    xQueueSend(s_frames, &p, 0);
    s_framesDropped++;
  }
}

#if IS_3ESP && !IS_NODE
// Left 3 ESP: node sensors (channels 2..5) arrive as raw 100 Hz samples over BLE. Fuse every queued sample in
// order (its own dt), so BLE jitter delays a finger by a few ms but never distorts its orientation.
// Returns the node slots that count as valid in this cycle.
static int8_t slotOfChannel(uint8_t ch) {
  for (uint8_t i = 0; i < N; i++) if (SENSOR_TCA_CH[i] == ch) return (int8_t)i;
  return -1;
}

static uint8_t remoteCycle(uint32_t nowMs) {
  for (uint8_t node = 0; node < nproto::N_NODES; node++) {
    nodes::Sample ns;
    while (nodes::pop(node, ns)) {
      float dt = (1 + ns.gapBefore) / (float)SAMPLE_RATE_HZ;
      if (dt > 0.1f) dt = 0.1f;
      for (uint8_t k = 0; k < nproto::N_PER_NODE; k++) {
        int8_t i = slotOfChannel((uint8_t)(2 + node * nproto::N_PER_NODE + k));
        if (i < 0 || !(ns.valid & (1u << k))) continue;
        SensorRt& s = s_s[i];
        if (s.state != SState::UP) {   // (re)appeared: restart its fusion, heading re-seeded from the palm
          markReset(i);
          if (s.everUp) s_reinits++;
          else s.resetFlag = false;     // first time since boot: not a re-connection
          s.state = SState::UP;
          s.everUp = true;
        }
        backend::Sample smp;
        mpu::toSample(ns.raw[k], smp);
        process(i, smp, dt, ns.tHubUs);
        s.lastOkMs = nowMs;
        // pose relative to the palm AT THE SAME INSTANT (for re-seeding after a reconnection)
        Quat pq; Vec3 g0, a0;
        if (i != 0 && s.fusion.initialized && s_s[0].fusion.initialized && histAt(0, ns.tHubUs, pq, g0, a0)) {
          s.relToPalm = mul(conj(pq), s.fusion.q);
          s.relKnown = true;
        }
      }
    }
  }
  uint8_t ok = 0;
  for (uint8_t i = 0; i < N; i++) {
    if (backend::isLocal(i)) continue;
    SensorRt& s = s_s[i];
    if (s.state == SState::UP && nowMs - s.lastOkMs > NODE_ALIVE_MS) { s.state = SState::DOWN; s.qValid = false; }
    // valid while the node is alive: a late BLE packet holds the last orientation instead of dropping the finger
    if (s.state == SState::UP && s.qValid) ok |= 1u << i;
  }
  return ok;
}
#endif

static void sensorTask(void*) {
  const TickType_t period = pdMS_TO_TICKS(1000 / SAMPLE_RATE_HZ);
  TickType_t last = xTaskGetTickCount();
  uint32_t prevUs = micros();
  backend::Sample smp[N];
  for (;;) {
    vTaskDelayUntil(&last, period);
    if (!bus::lock(I2C_LOCK_TIMEOUT_MS)) { s_overruns++; continue; }
    uint32_t tUs = micros();
    uint8_t okNow = 0;
    for (uint8_t i = 0; i < N; i++) {
      SensorRt& s = s_s[i];
      if (s.state != SState::UP || !backend::isLocal(i)) continue;
      if (backend::read(i, smp[i])) { okNow |= 1u << i; s.failStreak = 0; }
      else if (++s.failStreak >= SENSOR_FAIL_THRESHOLD) { s.state = SState::DOWN; s.lastTryMs = millis(); }
    }
    // at most one re-init attempt per cycle
    uint32_t nowMs = millis();
    for (uint8_t i = 0; i < N; i++) {
      SensorRt& s = s_s[i];
      if (s.state == SState::DOWN && backend::isLocal(i) && nowMs - s.lastTryMs >= SENSOR_RETRY_MS) {
        s.lastTryMs = nowMs;
        if (backend::reinit(i)) { s.state = SState::UP; s.failStreak = 0; s_reinits++; markReset(i); }
        break;
      }
    }
    bus::unlock();

    float dt = (tUs - prevUs) * 1e-6f;
    prevUs = tUs;
    if (dt <= 0.0f || dt > 0.1f) dt = 1.0f / SAMPLE_RATE_HZ;

    if (s_calRequest) { s_calRequest = false; startCal(); }
    for (uint8_t i = 0; i < N; i++)
      if (okNow & (1u << i)) process(i, smp[i], dt, tUs);
#if IS_3ESP && !IS_NODE
    okNow |= remoteCycle(nowMs);
#endif
    if ((okNow & 1u) && s_s[0].fusion.initialized)
      for (uint8_t i = 1; i < N; i++)
        if ((okNow & (1u << i)) && backend::isLocal(i) && s_s[i].fusion.initialized) {
          s_s[i].relToPalm = mul(conj(s_s[0].fusion.q), s_s[i].fusion.q);
          s_s[i].relKnown = true;
        }
    if (s_calActive && ++s_calCount >= s_calTarget) finishCal();

    uint8_t up = 0;
    for (uint8_t i = 0; i < N; i++) if (s_s[i].state == SState::UP) up |= 1u << i;
    s_okMask = up;

    if (++s_sampleInFrame >= SAMPLES_PER_FRAME) { s_sampleInFrame = 0; emitFrame(tUs, okNow); }
  }
}

// ----------------------------------------------------------------- public
bool begin() {
  for (uint8_t i = 0; i < N; i++) {
    if (axisMapDet(AXIS_MAP[i]) != 1) {
      Serial.printf("[IMU] FATAL: AXIS_MAP sensor %u bukan rotasi (det != +1). Perbaiki config.h.\n", i);
      return false;
    }
    markReset(i);
    s_s[i].resetFlag = false;
    s_s[i].needsSeed = false;   // boot: plain init from gravity
  }
  s_frames = xQueueCreate(16, sizeof(proto::FramePkt));
  s_cal = xQueueCreate(4, sizeof(CalMsg));
#if IS_3ESP
  for (uint8_t i = 0; i < N; i++)
    for (uint8_t j = 0; j < i; j++)
      if (SENSOR_TCA_CH[i] > 5 || SENSOR_TCA_CH[i] == SENSOR_TCA_CH[j]) {
        Serial.printf("[IMU] FATAL: SENSOR_TCA_CH harus berisi 0..5 tanpa ganda (jam kiri 3 ESP). Perbaiki config.h.\n");
        return false;
      }
#endif
  bus::lock(1000);
  if (HAS_TCA && !bus::tcaPresent()) Serial.printf("[IMU] ERROR: TCA9548A tidak menjawab di 0x%02X\n", TCA_ADDR);
  uint8_t mask = backend::initAll();
  bus::unlock();
#if IS_3ESP && !IS_NODE
  // The three ESPs share one battery and boot together: give the nodes time to be found and connected, so the
  // boot report and the boot gyro calibration include their sensors.
  {
    uint8_t want = 0, have = 0;
    for (uint8_t i = 0; i < N; i++) if (!backend::isLocal(i)) want |= 1u << i;
    uint32_t t0 = millis(), lastMsg = 0;
    for (;;) {
      have = 0;
      for (uint8_t i = 0; i < N; i++) {
        if (backend::isLocal(i)) continue;
        uint8_t ch = SENSOR_TCA_CH[i] - 2;
        if (nodes::sensorSeen(ch / nproto::N_PER_NODE, ch % nproto::N_PER_NODE)) have |= 1u << i;
      }
      if (have == want || millis() - t0 > NODE_BOOT_WAIT_MS) break;
      if (millis() - lastMsg >= 2000) {
        lastMsg = millis();
        Serial.printf("[NODE] menunggu ESP-A/ESP-B (%s: %s, %s: %s)...\n", NODE_NAME[0],
                      nodes::connected(0) ? "tersambung" : "belum", NODE_NAME[1], nodes::connected(1) ? "tersambung" : "belum");
      }
      delay(50);
    }
    mask |= have;
  }
#endif
  for (uint8_t i = 0; i < N; i++) {
    // node sensors become UP when their first sample is fused (remoteCycle)
    s_s[i].state = (backend::isLocal(i) && (mask & (1u << i))) ? SState::UP : SState::DOWN;
    s_s[i].lastTryMs = millis();
  }
  const char* const* names = NAMES;
  auto ax = [](int8_t c) { static char b[3][3]; static int k = 0; char* o = b[k++ % 3];
                           o[0] = c > 0 ? '+' : '-'; o[1] = "XYZ"[(c < 0 ? -c : c) - 1]; o[2] = 0; return o; };
  for (uint8_t i = 0; i < N; i++) {
    const sq::AxisMap& m = AXIS_MAP[i];
#if IS_3ESP
    static const char* where[6] = {"ESP utama 0x68", "ESP utama 0x69", "ESP-A 0x68", "ESP-A 0x69", "ESP-B 0x68", "ESP-B 0x69"};
    Serial.printf("[IMU] %-6s ch%u: %s (%s) map %s%s%s\n", names[i], SENSOR_TCA_CH[i],
                  (mask & (1u << i)) ? "OK" : "TIDAK ADA", where[SENSOR_TCA_CH[i]], ax(m.c[0]), ax(m.c[1]), ax(m.c[2]));
#else
    Serial.printf("[IMU] %-6s TCA ch%u: %s (WHO_AM_I 0x%02X) map %s%s%s\n", names[i], SENSOR_TCA_CH[i],
                  (mask & (1u << i)) ? "OK" : "TIDAK ADA", backend::whoAmI(i), ax(m.c[0]), ax(m.c[1]), ax(m.c[2]));
#endif
  }
  s_bootMask = mask;
  s_okMask = mask;
  startCal();   // boot gyro calibration (retries while the hand moves)
  xTaskCreatePinnedToCore(sensorTask, "sensors", 6144, nullptr, 5, &s_task, SENSOR_CORE);
  return true;
}

bool popFrame(proto::FramePkt& out) { return s_frames && xQueueReceive(s_frames, &out, 0) == pdTRUE; }
void requestGyroCal() { s_bootTriesLeft = 0; s_calRequest = true; }
bool popCalResult(uint8_t& result, uint8_t& mask) {
  CalMsg m;
  if (!s_cal || xQueueReceive(s_cal, &m, 0) != pdTRUE) return false;
  result = m.result; mask = m.used;
  s_lastCal = m;
  return true;
}

void printLastCal(Print& out) {
  const char* const* names = NAMES;
  out.printf("[CAL]   per sensor (batas: std gyro %.1f deg/s, beda paruh %.1f deg/s, gravitasi %.1f deg, |a| %.2f m/s2):\n",
             GYRO_STILL_STD * 57.2958f, GYRO_STILL_HALF_DIFF * 57.2958f, GYRO_STILL_ACC_ANGLE * 57.2958f,
             GYRO_STILL_ACC_TOL * GRAVITY);
  for (uint8_t i = 0; i < N; i++)
    out.printf("[CAL]     %-6s std %5.2f  paruh %5.2f  grav %5.2f  |a| %5.3f  %s\n", names[i], s_lastCal.stdDps[i],
               s_lastCal.halfDps[i], s_lastCal.accDeg[i], s_lastCal.accSpan[i],
               !(s_lastCal.used >> i & 1) ? "-" : (s_lastCal.stillMask >> i & 1) ? "diam" : "BERGERAK");
}
uint8_t okMask() { return s_okMask; }
uint8_t bootMask() { return s_bootMask; }
bool biasOk() { return s_biasOk; }
bool calibrating() { return s_calActive || s_calRequest; }
uint32_t overruns() { return s_overruns; }
uint32_t framesDropped() { return s_framesDropped; }
uint32_t reinits() { return s_reinits; }
#if IS_3ESP && !IS_NODE
void lateStats(uint32_t& late, uint32_t& total) { late = s_lateFrames; total = s_nodeFrames; }
#endif

void rawSnapshot(Vec3 rawAccChip[N], float gyroNorm[N]) {
  portENTER_CRITICAL(&s_mux);
  for (uint8_t i = 0; i < N; i++) { rawAccChip[i] = s_s[i].rawAccChip; gyroNorm[i] = s_s[i].gyroNorm; }
  portEXIT_CRITICAL(&s_mux);
}

void snapshot(Vec3 acc[N], Vec3 gyro[N], Quat q[N]) {
  portENTER_CRITICAL(&s_mux);
  for (uint8_t i = 0; i < N; i++) { acc[i] = s_s[i].acc; gyro[i] = s_s[i].gyro; q[i] = s_s[i].q; }
  portEXIT_CRITICAL(&s_mux);
}

void printBias(Print& out) {
  out.printf("[BIAS] %s (deg/s, sumbu chip)%s\n", s_biasOk ? "terkalibrasi" : "BELUM terkalibrasi",
             backend::absorbsBias() ? " - mode DMP: bias ditulis ke register offset chip" : "");
  for (uint8_t i = 0; i < N; i++)
    out.printf("  s%u: %+.3f %+.3f %+.3f\n", i, s_s[i].bias[0] * 57.2958f, s_s[i].bias[1] * 57.2958f,
               s_s[i].bias[2] * 57.2958f);
}

void scanChannels(Print& out) {
  if (!bus::lock(200)) { out.println("[SCAN] bus sibuk"); return; }
#if !HAS_TCA
  out.printf("[SCAN] bus I2C ESP ini (SDA GPIO%d, SCL GPIO%d):", PIN_I2C_SDA, PIN_I2C_SCL);
  bool any = false;
  for (uint8_t a = 0x08; a < 0x78; a++)
    if (bus::probe(a)) { out.printf(" 0x%02X", a); any = true; }
  out.println(any ? "   (harus ada 0x68 dan 0x69)" : " tidak ada perangkat (cek daya, SDA/SCL)");
  bus::unlock();
#if IS_3ESP && !IS_NODE
  nodes::printStatus(out);
#endif
  return;
#endif
  if (!bus::tcaPresent()) {
    // Without the mux, show what the main bus answers: tells a wrong TCA address
    // (A0..A2 not grounded -> 0x71..0x77) from a dead / unpowered / miswired TCA.
    out.printf("[SCAN] TCA9548A tidak menjawab di 0x%02X. Bus utama (SDA D4, SCL D5):", TCA_ADDR);
    bool any = false;
    for (uint8_t a = 0x08; a < 0x78; a++)
      if (bus::probe(a)) { out.printf(" 0x%02X", a); any = true; }
    out.println(any ? "" : " tidak ada perangkat (cek daya TCA, SDA/SCL, RESET)");
  }
  out.println("[SCAN] TCA9548A channel 0..7:");
  for (uint8_t ch = 0; ch < 8; ch++) {
    if (!bus::tcaSelect(ch)) { out.printf("  ch%u: TCA gagal\n", ch); continue; }
    out.printf("  ch%u:", ch);
    bool any = false;
    for (uint8_t a = 0x08; a < 0x78; a++) {
      if (a == TCA_ADDR) continue;
      if (bus::probe(a)) { out.printf(" 0x%02X", a); any = true; }
    }
    out.println(any ? "" : " -");
  }
  bus::tcaInvalidate();
  bus::unlock();
}

}  // namespace imu
