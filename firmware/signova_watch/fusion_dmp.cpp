// Backend for FUSION_MODE_DMP (fallback): quaternion from the MPU6050 DMP (MotionApps 2.0,
// library "MPU6050" by Electronic Cats). Accel stays at the DMP's +-2 g, gyro +-2000 deg/s.
// Only the parts that cannot run on the PC live here; check on hardware (README, "Mode DMP").
#include "config.h"
#if FUSION_MODE == FUSION_MODE_DMP
#include "imu_backend.h"
#include "i2c_bus.h"
#include <MPU6050_6Axis_MotionApps20.h>

namespace backend {

static MPU6050_6Axis_MotionApps20 s_mpu[proto::N_SENSORS];
static uint8_t s_who[proto::N_SENSORS] = {};
static uint16_t s_packet = 42;
static constexpr float DEG2RAD = 0.01745329252f;
static constexpr float DMP_GYRO_LSB_PER_DPS = 16.4f;   // dmpInitialize sets +-2000 deg/s
static constexpr float DMP_ACC_LSB_PER_G = 16384.0f;   // +-2 g (reset default, DMP expects it)

static bool configure(uint8_t i) {
  if (!bus::tcaSelect(SENSOR_TCA_CH[i])) return false;
  s_who[i] = s_mpu[i].getDeviceID() << 1;
  if (s_mpu[i].dmpInitialize() != 0) return false;   // resets the chip, loads the DMP image
  // FIFO rate = 200 Hz / (1 + div): div 3 -> 50 Hz (same memory location the library writes).
  const uint8_t rate[2] = {0x00, (uint8_t)(200 / SAMPLE_RATE_HZ - 1)};
  if (!s_mpu[i].writeMemoryBlock(rate, 2, 0x02, 0x16)) return false;
  s_mpu[i].setDMPEnabled(true);
  s_mpu[i].resetFIFO();
  s_packet = s_mpu[i].dmpGetFIFOPacketSize();
  bus::tcaInvalidate();   // the library talks to the chip directly; keep our cache honest
  bus::tcaSelect(SENSOR_TCA_CH[i]);
  return true;
}

uint8_t initAll() {
  uint8_t mask = 0;
  for (uint8_t i = 0; i < proto::N_SENSORS; i++)
    if (configure(i)) mask |= 1u << i;
  return mask;
}

bool reinit(uint8_t i) { return configure(i); }
bool isLocal(uint8_t) { return true; }

bool read(uint8_t i, Sample& s) {
  if (!bus::tcaSelect(SENSOR_TCA_CH[i])) return false;
  uint8_t pkt[64];
  if (s_packet > sizeof(pkt) || s_mpu[i].GetCurrentFIFOPacket(pkt, (uint8_t)s_packet) != 1) return false;
  int16_t q[4];
  s_mpu[i].dmpGetQuaternion(q, pkt);
  s.q = sq::normalize(sq::Quat{q[0] / 16384.0f, q[1] / 16384.0f, q[2] / 16384.0f, q[3] / 16384.0f});
  s.hasQ = true;
  int16_t ax, ay, az, gx, gy, gz;   // raw registers: known scale, chip offsets applied
  s_mpu[i].getMotion6(&ax, &ay, &az, &gx, &gy, &gz);
  const int16_t a[3] = {ax, ay, az}, g[3] = {gx, gy, gz};
  for (int k = 0; k < 3; k++) {
    s.acc[k] = a[k] * (GRAVITY / DMP_ACC_LSB_PER_G);
    s.gyro[k] = g[k] * (DEG2RAD / DMP_GYRO_LSB_PER_DPS);
  }
  return true;
}

bool absorbsBias() { return true; }

// Gyro offset registers count in +-1000 deg/s units (32.8 LSB/(deg/s)) = 2 x the +-2000 LSB.
void applyBias(uint8_t i, const float biasChip[3]) {
  if (!bus::tcaSelect(SENSOR_TCA_CH[i])) return;
  int16_t d[3];
  for (int k = 0; k < 3; k++) d[k] = (int16_t)lrintf(2.0f * biasChip[k] / DEG2RAD * DMP_GYRO_LSB_PER_DPS);
  s_mpu[i].setXGyroOffset(s_mpu[i].getXGyroOffset() - d[0]);
  s_mpu[i].setYGyroOffset(s_mpu[i].getYGyroOffset() - d[1]);
  s_mpu[i].setZGyroOffset(s_mpu[i].getZGyroOffset() - d[2]);
}

uint8_t accFullScaleG() { return 2; }
uint8_t whoAmI(uint8_t i) { return s_who[i]; }

}  // namespace backend
#endif
