#include "sensor_manager.h"
#include <Wire.h>

// Register MPU6050
static constexpr uint8_t REG_SMPLRT_DIV   = 0x19;
static constexpr uint8_t REG_CONFIG       = 0x1A;
static constexpr uint8_t REG_GYRO_CONFIG  = 0x1B;
static constexpr uint8_t REG_ACCEL_CONFIG = 0x1C;
static constexpr uint8_t REG_ACCEL_XOUT_H = 0x3B;
static constexpr uint8_t REG_PWR_MGMT_1   = 0x6B;
static constexpr uint8_t REG_WHO_AM_I     = 0x75;

bool SensorManager::busInit() {
  bool ok = Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  Wire.setClock(I2C_CLOCK_HZ);
  Wire.setTimeOut(I2C_TIMEOUT_MS);
  _curCh = 0xFF;
  return ok;
}

void SensorManager::tcaResetPulse() {
  if (PIN_TCA_RESET < 0) return;
  pinMode(PIN_TCA_RESET, OUTPUT);
  digitalWrite(PIN_TCA_RESET, LOW);
  delayMicroseconds(20);
  digitalWrite(PIN_TCA_RESET, HIGH);
  delayMicroseconds(200);
  _curCh = 0xFF;  // setelah reset semua channel mati
}

void SensorManager::busRecover() {
  uint32_t now = millis();
  if (now - _lastRecoverMs < BUS_RECOVER_MIN_MS) return;
  _lastRecoverMs = now;
  _busRecoveries++;
  Serial.println("[LSENS] WARN: recover bus I2C (Wire restart + reset TCA)");
  Wire.end();
  busInit();
  tcaResetPulse();
  _tcaFailStreak = 0;
}

bool SensorManager::tcaSelect(uint8_t ch) {
  if (ch == _curCh) return true;
  Wire.beginTransmission(TCA_ADDR);
  Wire.write((uint8_t)(1u << ch));
  if (Wire.endTransmission() != 0) {
    _curCh = 0xFF;
    if (++_tcaFailStreak >= TCA_FAIL_RECOVER) busRecover();
    return false;
  }
  _curCh = ch;
  _tcaFailStreak = 0;
  return true;
}

bool SensorManager::writeReg(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(reg);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

bool SensorManager::readReg(uint8_t reg, uint8_t& val) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((uint8_t)MPU_ADDR, (size_t)1, true) != 1) return false;
  val = Wire.read();
  return true;
}

bool SensorManager::configureSensor(uint8_t i) {
  if (!tcaSelect(FINGER_TCA_CH[i])) return false;
  uint8_t who = 0;
  if (!readReg(REG_WHO_AM_I, who)) return false;
  _h[i].whoami = who;
  if (who != MPU_WHOAMI_EXPECTED && !ALLOW_UNEXPECTED_WHOAMI) return false;
  return writeReg(REG_PWR_MGMT_1, 0x01)                 // bangun, clock PLL gyro X
      && writeReg(REG_SMPLRT_DIV, 0)
      && writeReg(REG_CONFIG, MPU_DLPF_CFG)
      && writeReg(REG_GYRO_CONFIG, (uint8_t)(MPU_GYRO_FS << 3))
      && writeReg(REG_ACCEL_CONFIG, (uint8_t)(MPU_ACCEL_FS << 3));
}

uint8_t SensorManager::begin() {
  busInit();
  tcaResetPulse();

  Wire.beginTransmission(TCA_ADDR);
  if (Wire.endTransmission() != 0) {
    Serial.printf("[LSENS] ERROR: TCA9548A tidak merespons di 0x%02X (cek wiring/pull-up/alamat)\n", TCA_ADDR);
  }

  // Reset perangkat semua sensor (hanya saat boot; boleh memblok)
  for (uint8_t i = 0; i < NUM_FINGERS; i++) {
    if (tcaSelect(FINGER_TCA_CH[i])) writeReg(REG_PWR_MGMT_1, 0x80);
  }
  delay(100);

  uint8_t found = 0;
  uint32_t now = millis();
  for (uint8_t i = 0; i < NUM_FINGERS; i++) {
    SensorHealth& h = _h[i];
    h = SensorHealth();
    if (configureSensor(i)) {
      h.state = SensorState::WARMUP;
      h.warmupUntilMs = now + SENSOR_WARMUP_MS;
      found++;
      Serial.printf("[LSENS] Jari %u (TCA ch%u): OK, WHO_AM_I=0x%02X%s\n", i + 1, FINGER_TCA_CH[i], h.whoami,
                    h.whoami != MPU_WHOAMI_EXPECTED ? "  <-- tidak sesuai 0x68 (klon?)" : "");
    } else {
      h.state = SensorState::DOWN;
      h.lastTryMs = now;
      Serial.printf("[LSENS] Jari %u (TCA ch%u): GAGAL init\n", i + 1, FINGER_TCA_CH[i]);
    }
  }
  return found;
}

bool SensorManager::readSensor(uint8_t i, int16_t out[6]) {
  if (!tcaSelect(FINGER_TCA_CH[i])) return false;
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(REG_ACCEL_XOUT_H);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((uint8_t)MPU_ADDR, (size_t)14, true) != 14) return false;
  uint8_t b[14];
  for (uint8_t k = 0; k < 14; k++) b[k] = Wire.read();
  // Urutan register: ACCEL XYZ (0..5), TEMP (6..7), GYRO XYZ (8..13), big-endian
  out[0] = (int16_t)((b[0] << 8) | b[1]);
  out[1] = (int16_t)((b[2] << 8) | b[3]);
  out[2] = (int16_t)((b[4] << 8) | b[5]);
  out[3] = (int16_t)((b[8] << 8) | b[9]);
  out[4] = (int16_t)((b[10] << 8) | b[11]);
  out[5] = (int16_t)((b[12] << 8) | b[13]);
  // Semua enam nol praktis mustahil pada sensor hidup (gravitasi + noise gyro) -> anggap gagal
  if ((out[0] | out[1] | out[2] | out[3] | out[4] | out[5]) == 0) return false;
  return true;
}

bool SensorManager::maintain(uint8_t i, uint32_t nowMs) {
  SensorHealth& h = _h[i];
  if (h.state == SensorState::DOWN) {
    if (nowMs - h.lastTryMs >= SENSOR_REINIT_MS) {
      h.lastTryMs = nowMs;
      h.reinit++;
      if (configureSensor(i)) {
        h.state = SensorState::WARMUP;
        h.warmupUntilMs = nowMs + SENSOR_WARMUP_MS;
        h.consecFail = 0;
        Serial.printf("[LSENS] Jari %u pulih, warm-up\n", i + 1);
      }
    }
    return false;
  }
  if (h.state == SensorState::WARMUP) {
    if ((int32_t)(nowMs - h.warmupUntilMs) < 0) return false;
    h.state = SensorState::OK;
  }
  return true;
}

void SensorManager::readFrame(SensorFrame& f, uint32_t index, uint32_t tStartUs) {
  f.index = index;
  f.t_us = tStartUs;
  f.ok_mask = 0;
  memset(f.v, 0, sizeof(f.v));
  uint32_t nowMs = millis();

  for (uint8_t i = 0; i < NUM_FINGERS; i++) {
    SensorHealth& h = _h[i];
    if (!maintain(i, nowMs)) continue;

    if (readSensor(i, f.v[i])) {
      f.ok_mask |= (1u << i);
      h.ok++;
      h.consecFail = 0;
    } else {
      memset(f.v[i], 0, sizeof(f.v[i]));
      h.fail++;
      if (++h.consecFail >= SENSOR_FAIL_THRESHOLD) {
        h.state = SensorState::DOWN;
        h.lastTryMs = nowMs;
        Serial.printf("[LSENS] Jari %u DOWN (gagal %u kali berturut-turut)\n", i + 1, h.consecFail);
      }
    }
  }
}

// Dipanggil dari loop() saat TIDAK streaming. Tanpa ini status sensor di heartbeat membeku
// pada nilai boot (WARMUP dianggap belum OK) dan sensor DOWN tidak pernah dicoba pulih.
void SensorManager::service() {
  uint32_t nowMs = millis();
  bool probe = (nowMs - _lastProbeMs >= SENSOR_PROBE_MS);
  if (probe) _lastProbeMs = nowMs;
  for (uint8_t i = 0; i < NUM_FINGERS; i++) {
    SensorHealth& h = _h[i];
    bool usable = maintain(i, nowMs);
    if (!usable || !probe) continue;
    // Probe: sensor harus menjawab dan TIDAK dalam mode sleep (PWR_MGMT_1 bit 6).
    // Sleep berarti sensor ter-reset (mis. drop tegangan) dan perlu dikonfigurasi ulang.
    uint8_t pwr = 0x40;
    bool ok = tcaSelect(FINGER_TCA_CH[i]) && readReg(REG_PWR_MGMT_1, pwr) && !(pwr & 0x40);
    if (ok) {
      h.consecFail = 0;
    } else if (++h.consecFail >= SENSOR_FAIL_THRESHOLD) {
      h.state = SensorState::DOWN;
      h.lastTryMs = nowMs;
      Serial.printf("[LSENS] Jari %u DOWN (probe idle gagal %u kali)\n", i + 1, h.consecFail);
    }
  }
}

void SensorManager::resetCounters() {
  for (uint8_t i = 0; i < NUM_FINGERS; i++) {
    _h[i].ok = _h[i].fail = _h[i].reinit = 0;
  }
  _busRecoveries = 0;
}

void SensorManager::scanChannels(Print& out) {
  out.println("[SCAN] Memindai channel TCA 0..7 (alamat 0x08..0x77)");
  for (uint8_t ch = 0; ch < 8; ch++) {
    if (!tcaSelect(ch)) { out.printf("  ch%u: gagal memilih channel\n", ch); continue; }
    out.printf("  ch%u:", ch);
    bool any = false;
    for (uint8_t a = 0x08; a <= 0x77; a++) {
      if (a == TCA_ADDR) continue;
      Wire.beginTransmission(a);
      if (Wire.endTransmission() == 0) { out.printf(" 0x%02X", a); any = true; }
    }
    out.println(any ? "" : " (kosong)");
  }
  _curCh = 0xFF;  // paksa pilih ulang channel pada siklus berikutnya
}
