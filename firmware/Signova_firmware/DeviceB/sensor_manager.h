#pragma once
#include <Arduino.h>
#include "config.h"

struct SensorFrame {
  uint32_t index;                   // nomor slot sejak boot (waktu kanonik = index / SAMPLE_RATE_HZ)
  uint32_t t_us;                    // micros() saat siklus baca dimulai
  uint8_t  ok_mask;                 // bit i = 1 jika jari i valid pada frame ini
  int16_t  v[NUM_FINGERS][6];       // ax, ay, az, gx, gy, gz (mentah); 0 jika tidak valid
};

enum class SensorState : uint8_t { DOWN, WARMUP, OK };

struct SensorHealth {
  SensorState state = SensorState::DOWN;
  uint8_t  whoami = 0;
  uint8_t  consecFail = 0;
  uint32_t ok = 0, fail = 0, reinit = 0;
  uint32_t lastTryMs = 0, warmupUntilMs = 0;
};

class SensorManager {
 public:
  uint8_t begin();                                   // return jumlah sensor yang terdeteksi
  void readFrame(SensorFrame& f, uint32_t index, uint32_t tStartUs);
  const SensorHealth& health(uint8_t i) const { return _h[i]; }
  uint32_t busRecoveries() const { return _busRecoveries; }
  uint8_t stateMask() const {                        // bit i = 1 jika sensor i berstatus OK
    uint8_t m = 0;
    for (uint8_t i = 0; i < NUM_FINGERS; i++) if (_h[i].state == SensorState::OK) m |= (1u << i);
    return m;
  }
  void resetCounters();
  void service();                                    // panggil saat IDLE: promosi warm-up, probe kesehatan, init ulang sensor DOWN
  void scanChannels(Print& out);                     // diagnostik, memblok ~puluhan ms

 private:
  bool busInit();
  void tcaResetPulse();
  void busRecover();
  bool tcaSelect(uint8_t ch);
  bool writeReg(uint8_t reg, uint8_t val);
  bool readReg(uint8_t reg, uint8_t& val);
  bool configureSensor(uint8_t i);
  bool readSensor(uint8_t i, int16_t out[6]);
  bool maintain(uint8_t i, uint32_t nowMs);          // true jika sensor boleh dibaca sekarang

  SensorHealth _h[NUM_FINGERS];
  uint8_t  _curCh = 0xFF;
  uint8_t  _tcaFailStreak = 0;
  uint32_t _lastRecoverMs = 0;
  uint32_t _busRecoveries = 0;
  uint32_t _lastProbeMs = 0;
};
