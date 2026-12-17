// Backend for FUSION_MODE_MAHONY: raw MPU6050 registers (accel +-8 g, gyro +-2000 deg/s).
// TCA builds: every sensor behind a TCA9548A channel at 0x68. Left 3 ESP: the hub's own two sensors at
// 0x68 / 0x69 (channels 0, 1); channels 2..5 live on the nodes and arrive over BLE (imu.cpp, nodes.cpp).
#include "config.h"
#if FUSION_MODE == FUSION_MODE_MAHONY
#include "imu_backend.h"
#include "i2c_bus.h"

namespace mpu {

static constexpr uint8_t REG_SMPLRT_DIV = 0x19, REG_CONFIG = 0x1A, REG_GYRO_CONFIG = 0x1B,
                         REG_ACCEL_CONFIG = 0x1C, REG_ACCEL_XOUT_H = 0x3B, REG_PWR_MGMT_1 = 0x6B,
                         REG_WHO_AM_I = 0x75;
static constexpr float DEG2RAD = 0.01745329252f;

void resetDevice(uint8_t addr) { bus::writeReg(addr, REG_PWR_MGMT_1, 0x80); }

bool configure(uint8_t addr, uint8_t* who) {
  uint8_t w = 0;
  if (!bus::readRegs(addr, REG_WHO_AM_I, &w, 1)) return false;
  if (who) *who = w;
  uint8_t accCfg = (uint8_t)(MPU_ACCEL_FS << 3), check = 0xFF;
  return bus::writeReg(addr, REG_PWR_MGMT_1, 0x01)   // wake, clock = PLL gyro X
      && bus::writeReg(addr, REG_SMPLRT_DIV, 0)      // 1 kHz internal, always fresh registers
      && bus::writeReg(addr, REG_CONFIG, MPU_DLPF_CFG)
      && bus::writeReg(addr, REG_GYRO_CONFIG, (uint8_t)(MPU_GYRO_FS << 3))
      && bus::writeReg(addr, REG_ACCEL_CONFIG, accCfg)
      && bus::readRegs(addr, REG_ACCEL_CONFIG, &check, 1) && (check & 0x18) == accCfg;
}

// raw = ax ay az gx gy gz (register units). False = bus error or all-zero (sensor in reset / not answering).
bool readRaw(uint8_t addr, int16_t raw[6]) {
  uint8_t b[14];
  if (!bus::readRegs(addr, REG_ACCEL_XOUT_H, b, 14)) return false;
  int16_t v[7];
  for (int k = 0; k < 7; k++) v[k] = (int16_t)((b[2 * k] << 8) | b[2 * k + 1]);
  if ((v[0] | v[1] | v[2] | v[4] | v[5] | v[6]) == 0) return false;   // v[3] = temperature
  raw[0] = v[0]; raw[1] = v[1]; raw[2] = v[2]; raw[3] = v[4]; raw[4] = v[5]; raw[5] = v[6];
  return true;
}

void toSample(const int16_t raw[6], backend::Sample& s) {
  for (int k = 0; k < 3; k++) {
    s.acc[k] = raw[k] * (GRAVITY / ACC_LSB_PER_G);
    s.gyro[k] = raw[3 + k] * (DEG2RAD / GYRO_LSB_PER_DPS);
  }
  s.hasQ = false;
}

}  // namespace mpu

namespace backend {

static uint8_t s_who[proto::N_SENSORS] = {};

#if IS_3ESP
static uint8_t addrOf(uint8_t i) { return (uint8_t)(MPU_ADDR + SENSOR_TCA_CH[i]); }   // ch0 -> 0x68, ch1 -> 0x69
bool isLocal(uint8_t i) { return SENSOR_TCA_CH[i] < 2; }
#else
static uint8_t addrOf(uint8_t) { return MPU_ADDR; }
bool isLocal(uint8_t) { return true; }
#endif

static bool configure(uint8_t i) {
  if (!isLocal(i) || !bus::tcaSelect(SENSOR_TCA_CH[i])) return false;
  return mpu::configure(addrOf(i), &s_who[i]);
}

uint8_t initAll() {
  for (uint8_t i = 0; i < proto::N_SENSORS; i++)   // device reset, all at once
    if (isLocal(i) && bus::tcaSelect(SENSOR_TCA_CH[i])) mpu::resetDevice(addrOf(i));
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
  if (!isLocal(i) || !bus::tcaSelect(SENSOR_TCA_CH[i])) return false;
  int16_t raw[6];
  if (!mpu::readRaw(addrOf(i), raw)) return false;
  mpu::toSample(raw, s);
  return true;
}

bool absorbsBias() { return false; }
void applyBias(uint8_t, const float*) {}
uint8_t accFullScaleG() { return (uint8_t)(2u << MPU_ACCEL_FS); }
uint8_t whoAmI(uint8_t i) { return s_who[i]; }

}  // namespace backend
#endif
