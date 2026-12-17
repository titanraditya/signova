#pragma once
// Sensor task: reads 6 MPU6050 through the TCA9548A, runs the fusion, produces 50 Hz frames.
#include <Arduino.h>
#include "protocol.h"
#include "quat_math.h"

namespace imu {

bool begin();                                   // false = invalid AXIS_MAP (do not continue)
bool popFrame(proto::FramePkt& out);            // 50 Hz frames, ready to send
void requestGyroCal();                          // asynchronous, result via popCalResult
bool popCalResult(uint8_t& result, uint8_t& okMask);
void printLastCal(Print& out);                  // per-sensor spans of the last calibration window

uint8_t okMask();                               // sensors healthy right now
uint8_t bootMask();                             // sensors found at boot
bool biasOk();
bool calibrating();
uint32_t overruns();                            // sample cycles skipped (bus busy / late)
uint32_t framesDropped();                       // frame queue full (consumer too slow)
uint32_t reinits();
// Left 3 ESP hub: node-sensor values in frames that had to hold an older sample (BLE later than
// NODE_FRAME_DELAY_MS), and all node-sensor values sent. Tune NODE_FRAME_DELAY_MS from this on the real glove.
void lateStats(uint32_t& late, uint32_t& total);

// Debug snapshot (contract axes): acc m/s^2, gyro rad/s (bias removed), quaternion.
void snapshot(sq::Vec3 acc[proto::N_SENSORS], sq::Vec3 gyro[proto::N_SENSORS], sq::Quat q[proto::N_SENSORS]);
void printBias(Print& out);
// Uncalibrated accelerometer (chip axes, m/s^2) and |gyro| per sensor - for the accelerometer calibration.
void rawSnapshot(sq::Vec3 rawAccChip[proto::N_SENSORS], float gyroNorm[proto::N_SENSORS]);
void scanChannels(Print& out);                  // pauses sampling for a few ms

}  // namespace imu
