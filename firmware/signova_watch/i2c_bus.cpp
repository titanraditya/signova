#include "i2c_bus.h"
#include <Wire.h>
#include "config.h"

namespace bus {

static SemaphoreHandle_t s_mutex = nullptr;
static uint8_t s_curCh = 0xFF;
static uint8_t s_tcaFailStreak = 0;
static uint32_t s_errors = 0, s_recoveries = 0, s_lastRecoverMs = 0;

static void tcaResetPulse() {
  if (!HAS_TCA || PIN_TCA_RESET < 0) return;
  pinMode(PIN_TCA_RESET, OUTPUT);
  digitalWrite(PIN_TCA_RESET, LOW);
  delayMicroseconds(20);
  digitalWrite(PIN_TCA_RESET, HIGH);
  delayMicroseconds(200);
  s_curCh = 0xFF;
}

static void wireStart() {
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, I2C_CLOCK_HZ);
  Wire.setTimeOut(I2C_TIMEOUT_MS);
  s_curCh = 0xFF;
}

void begin() {
  if (!s_mutex) s_mutex = xSemaphoreCreateMutex();
  wireStart();
  tcaResetPulse();
}

bool lock(uint32_t timeoutMs) { return xSemaphoreTake(s_mutex, pdMS_TO_TICKS(timeoutMs)) == pdTRUE; }
void unlock() { xSemaphoreGive(s_mutex); }

void tcaInvalidate() { s_curCh = 0xFF; }

bool tcaPresent() { return HAS_TCA && probe(TCA_ADDR); }

bool tcaSelect(uint8_t ch) {
  if (!HAS_TCA) return true;   // left 3 ESP: no multiplexer, sensors addressed by 0x68 / 0x69
  if (ch == s_curCh) return true;
  Wire.beginTransmission(TCA_ADDR);
  Wire.write((uint8_t)(1u << ch));
  if (Wire.endTransmission() != 0) {
    s_curCh = 0xFF;
    s_errors++;
    if (++s_tcaFailStreak >= 3) recover();
    return false;
  }
  s_tcaFailStreak = 0;
  s_curCh = ch;
  return true;
}

bool writeReg(uint8_t addr, uint8_t reg, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  Wire.write(val);
  bool ok = Wire.endTransmission() == 0;
  if (!ok) s_errors++;
  return ok;
}

bool readRegs(uint8_t addr, uint8_t reg, uint8_t* out, uint8_t n) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) { s_errors++; return false; }
  if (Wire.requestFrom(addr, n, (uint8_t)true) != n) { s_errors++; return false; }
  for (uint8_t i = 0; i < n; i++) out[i] = Wire.read();
  return true;
}

bool probe(uint8_t addr) {
  Wire.beginTransmission(addr);
  return Wire.endTransmission() == 0;
}

void recover() {
  uint32_t now = millis();
  if (now - s_lastRecoverMs < 1000) return;
  s_lastRecoverMs = now;
  s_recoveries++;
  s_tcaFailStreak = 0;
  Wire.end();
  wireStart();
  tcaResetPulse();
}

uint32_t errors() { return s_errors; }
uint32_t recoveries() { return s_recoveries; }

}  // namespace bus
