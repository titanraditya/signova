#pragma once
#include <Arduino.h>
// Mutex bus I2C bersama (OLED + TCA9548A/MPU6050). Wire tidak aman untuk urutan transaksi lintas task.
// Aturan: setiap urutan transaksi (satu frame 5 sensor, satu baris OLED) dibungkus lock/unlock; tahan sesingkat mungkin.
namespace i2cbus {
bool begin();
bool lock(uint32_t timeoutMs);
void unlock();
}
