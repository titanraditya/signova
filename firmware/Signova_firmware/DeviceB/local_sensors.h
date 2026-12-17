#pragma once
#include <Arduino.h>
#include "sensor_note.h"

// Sensor lokal Device B (5x MPU6050 via TCA9548A). Pemilik sampling 100 Hz; bus I2C dibagi dengan OLED lewat i2cbus.
namespace localsensors {
bool begin();                                          // init sensor + task (idle sampai start)
void start(uint8_t streamId, uint32_t firstDueUs);     // frame 0 dijadwalkan pada firstDueUs (domain micros())
void stop();                                           // sisa frame dikirim sebagai note PARTIAL
bool popNote(SensNote& n);                             // non-blocking, dari GatewayTask
void flush();                                          // kosongkan queue note
uint8_t okMask();                                      // bit i = sensor i berstatus OK
bool streaming();
void requestScan();                                    // cetak hasil scan I2C per channel TCA (saat idle)
uint32_t skippedSlots();
uint32_t lockTimeouts();
uint32_t readMaxUs();
uint32_t noteDrops();
}
