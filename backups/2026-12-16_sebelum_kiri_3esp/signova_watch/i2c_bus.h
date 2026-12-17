#pragma once
// Shared I2C bus: TCA9548A multiplexer + MPU6050 register access + one mutex.
// Users: sensor task (every sample) and the OLED on the right watch (row by row).
#include <Arduino.h>

namespace bus {

void begin();                          // Wire + mutex + TCA reset pulse
bool lock(uint32_t timeoutMs);         // FreeRTOS mutex around multi-step transactions
void unlock();

bool tcaSelect(uint8_t ch);            // cached; invalidated on error
void tcaInvalidate();
bool tcaPresent();

bool writeReg(uint8_t addr, uint8_t reg, uint8_t val);
bool readRegs(uint8_t addr, uint8_t reg, uint8_t* out, uint8_t n);
bool probe(uint8_t addr);

void recover();                        // Wire restart + TCA reset (rate-limited)
uint32_t errors();                     // failed transactions (cumulative)
uint32_t recoveries();

}  // namespace bus
