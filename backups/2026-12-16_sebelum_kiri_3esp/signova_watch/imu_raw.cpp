// Backend for FUSION_MODE_MAHONY: raw MPU6050 registers (accel +-8 g, gyro +-2000 deg/s).
#include "config.h"
#if FUSION_MODE == FUSION_MODE_MAHONY
#include "imu_backend.h"
#include "i2c_bus.h"

namespace backend {

static constexpr uint8_t REG_SMPLRT_DIV = 0x19, REG_CONFIG = 0x1A, REG_GYRO_CONFIG = 0x1B,
                         REG_ACCEL_CONFIG = 0x1C, REG_ACCEL_XOUT_H = 0x3B, REG_PWR_MGMT_1 = 0x6B,
                         REG_WHO_AM_I = 0x75;
static uint8_t s_who[proto::N_SENSORS] = {};
static constexpr float DEG2RAD = 0.01745329252f;

static bool configure(uint8_t i) {
  if (!bus::tcaSelect(SENSOR_TCA_CH[i])) return false;
  uint8_t who = 0;
  if (!bus::readRegs(MPU_ADDR, REG_WHO_AM_I, &who, 1)) return false;
  s_who[i] = who;
  uint8_t accCfg = (uint8_t)(MPU_ACCEL_FS << 3), check = 0xFF;
  return bus::writeReg(MPU_ADDR, REG_PWR_MGMT_1, 0x01)   // wake, clock = PLL gyro X
      && bus::writeReg(MPU_ADDR, REG_SMPLRT_DIV, 0)      // 1 kHz internal, always fresh registers
      && bus::writeReg(MPU_ADDR, REG_CONFIG, MPU_DLPF_CFG)
      && bus::writeReg(MPU_ADDR, REG_GYRO_CONFIG, (uint8_t)(MPU_GYRO_FS << 3))
      && bus::writeReg(MPU_ADDR, REG_ACCEL_CONFIG, accCfg)
      && bus::readRegs(MPU_ADDR, REG_ACCEL_CONFIG, &check, 1) && (check & 0x18) == accCfg;
}

uint8_t initAll() {
  for (uint8_t i = 0; i < proto::N_SENSORS; i++)   // device reset, all at once
    if (bus::tcaSelect(SENSOR_TCA_CH[i])) bus::writeReg(MPU_ADDR, REG_PWR_MGMT_1, 0x80);
  delay(100);
  bus::tcaInvalidate();
  uint8_t mask = 0;
  for (uint8_t i = 0; i < proto::N_SENSORS; i++)
    if (configure(i)) mask |= 1u << i;
  delay(30);   // DLPF settles
  return mask;
}

bool reinit(uint8_t i) { return configure(i); }

bool read(uint8_t i, Sample& s) {
  if (!bus::tcaSelect(SENSOR_TCA_CH[i])) return false;
  uint8_t b[14];
  if (!bus::readRegs(MPU_ADDR, REG_ACCEL_XOUT_H, b, 14)) return false;
  int16_t v[7];
  for (int k = 0; k < 7; k++) v[k] = (int16_t)((b[2 * k] << 8) | b[2 * k + 1]);
  // v: ax ay az temp gx gy gz.  All-zero = sensor in reset / not answering properly.
  if ((v[0] | v[1] | v[2] | v[4] | v[5] | v[6]) == 0) return false;
  for (int k = 0; k < 3; k++) {
    s.acc[k] = v[k] * (GRAVITY / ACC_LSB_PER_G);
    s.gyro[k] = v[4 + k] * (DEG2RAD / GYRO_LSB_PER_DPS);
  }
  s.hasQ = false;
  return true;
}

bool absorbsBias() { return false; }
void applyBias(uint8_t, const float*) {}
uint8_t accFullScaleG() { return (uint8_t)(2u << MPU_ACCEL_FS); }
uint8_t whoAmI(uint8_t i) { return s_who[i]; }

}  // namespace backend
#endif
