#pragma once
// Sensor backend: one implementation per FUSION_MODE (imu_raw.cpp / fusion_dmp.cpp).
// Called only from the sensor task with the I2C bus locked.
#include <Arduino.h>
#include "quat_math.h"

namespace backend {

struct Sample {
  float gyro[3];   // rad/s, CHIP axes
  float acc[3];    // m/s^2 incl. gravity, CHIP axes
  bool hasQ;       // DMP: quaternion from the chip
  sq::Quat q;      // DMP: chip frame -> DMP world (Z up)
};

uint8_t initAll();                 // boot: reset + configure every sensor; returns ok mask
bool reinit(uint8_t i);            // after failures
bool read(uint8_t i, Sample& s);
bool absorbsBias();                // true: bias written into the chip (DMP); false: subtract in software
void applyBias(uint8_t i, const float biasChip[3]);
uint8_t accFullScaleG();
uint8_t whoAmI(uint8_t i);

}  // namespace backend
