#include "imu.h"
#include "config.h"
#include "i2c_bus.h"
#include "imu_backend.h"
#include "acc_cal.h"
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
static void process(uint8_t i, const backend::Sample& smpIn, float dt) {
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
      if (i != 0 && s.relKnown && palm.fusion.initialized)
        s.fusion.seed(seedHinge(mul(palm.fusion.q, s.relToPalm), qid(), acc));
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
}

static void emitFrame(uint32_t tUs, uint8_t okNow) {
  proto::FramePkt p{};
  p.type = proto::PKT_FRAME;
  p.seq = s_seq++;
  p.t_us = tUs;
  uint8_t ok = 0, flags = 0;
  for (uint8_t i = 0; i < N; i++) {
    SensorRt& s = s_s[i];
    if ((okNow & (1u << i)) && s.qValid) {
      ok |= 1u << i;
      p.q[i][0] = qToI16(s.q.w); p.q[i][1] = qToI16(s.q.x);
      p.q[i][2] = qToI16(s.q.y); p.q[i][3] = qToI16(s.q.z);
    }
    if (s.resetFlag) { flags |= proto::FF_SENSOR_RESET; s.resetFlag = false; }
  }
  if (ok & 1u) {
    const SensorRt& palm = s_s[0];
    p.gyro[0] = toI16(palm.gyro.x, proto::GYRO_UNITS);
    p.gyro[1] = toI16(palm.gyro.y, proto::GYRO_UNITS);
    p.gyro[2] = toI16(palm.gyro.z, proto::GYRO_UNITS);
    p.acc[0] = toI16(palm.acc.x, proto::ACC_UNITS);
    p.acc[1] = toI16(palm.acc.y, proto::ACC_UNITS);
    p.acc[2] = toI16(palm.acc.z, proto::ACC_UNITS);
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
      if (s.state != SState::UP) continue;
      if (backend::read(i, smp[i])) { okNow |= 1u << i; s.failStreak = 0; }
      else if (++s.failStreak >= SENSOR_FAIL_THRESHOLD) { s.state = SState::DOWN; s.lastTryMs = millis(); }
    }
    // at most one re-init attempt per cycle
    uint32_t nowMs = millis();
    for (uint8_t i = 0; i < N; i++) {
      SensorRt& s = s_s[i];
      if (s.state == SState::DOWN && nowMs - s.lastTryMs >= SENSOR_RETRY_MS) {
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
      if (okNow & (1u << i)) process(i, smp[i], dt);
    if ((okNow & 1u) && s_s[0].fusion.initialized)
      for (uint8_t i = 1; i < N; i++)
        if ((okNow & (1u << i)) && s_s[i].fusion.initialized) {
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
  bus::lock(1000);
  if (!bus::tcaPresent()) Serial.printf("[IMU] ERROR: TCA9548A tidak menjawab di 0x%02X\n", TCA_ADDR);
  uint8_t mask = backend::initAll();
  bus::unlock();
  for (uint8_t i = 0; i < N; i++) {
    s_s[i].state = (mask & (1u << i)) ? SState::UP : SState::DOWN;
    s_s[i].lastTryMs = millis();
  }
  static const char* names[N] = {"palm", "thumb", "index", "middle", "ring", "pinky"};
  auto ax = [](int8_t c) { static char b[3][3]; static int k = 0; char* o = b[k++ % 3];
                           o[0] = c > 0 ? '+' : '-'; o[1] = "XYZ"[(c < 0 ? -c : c) - 1]; o[2] = 0; return o; };
  for (uint8_t i = 0; i < N; i++) {
    const sq::AxisMap& m = AXIS_MAP[i];
    Serial.printf("[IMU] %-6s TCA ch%u: %s (WHO_AM_I 0x%02X) map %s%s%s\n", names[i], SENSOR_TCA_CH[i],
                  (mask & (1u << i)) ? "OK" : "TIDAK ADA", backend::whoAmI(i), ax(m.c[0]), ax(m.c[1]), ax(m.c[2]));
  }
  s_bootMask = mask;
  s_okMask = mask;
  startCal();   // boot gyro calibration (retries while the hand moves)
  xTaskCreatePinnedToCore(sensorTask, "sensors", 6144, nullptr, 5, &s_task, 1);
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
  static const char* names[N] = {"palm", "thumb", "index", "middle", "ring", "pinky"};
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
