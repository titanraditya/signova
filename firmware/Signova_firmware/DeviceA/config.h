#pragma once
// Signova Device A (Finger Unit) - Tahap 3: sensor + ESP-NOW ke Device B
// Target: XIAO ESP32-S3, Arduino-ESP32 core 3.1.1
#include <Arduino.h>

// ---------- Pin (GPIO; XIAO ESP32-S3: D4=GPIO5, D5=GPIO6, D3=GPIO4) ----------
constexpr int PIN_I2C_SDA   = 5;   // D4
constexpr int PIN_I2C_SCL   = 6;   // D5
constexpr int PIN_TCA_RESET = 4;   // D3, active-low. Isi -1 jika tidak dihubungkan.

// ---------- I2C ----------
constexpr uint32_t I2C_CLOCK_HZ   = 400000;
constexpr uint16_t I2C_TIMEOUT_MS = 5;
constexpr uint8_t  TCA_ADDR       = 0x70;
constexpr uint8_t  MPU_ADDR       = 0x68;

// ---------- Sensor ----------
constexpr uint8_t NUM_FINGERS = 5;
// Jari 1 (jempol) ... jari 5 (kelingking) -> channel TCA (sesuai wiring aktual)
constexpr uint8_t FINGER_TCA_CH[NUM_FINGERS] = {2, 3, 4, 5, 6};

constexpr uint16_t SAMPLE_RATE_HZ   = 100;
constexpr uint32_t SAMPLE_PERIOD_US = 1000000UL / SAMPLE_RATE_HZ;

constexpr uint8_t MPU_DLPF_CFG = 3;  // ~44 Hz accel / ~42 Hz gyro
constexpr uint8_t MPU_ACCEL_FS = 1;  // ±4g
constexpr uint8_t MPU_GYRO_FS  = 1;  // ±500 dps
constexpr uint8_t MPU_WHOAMI_EXPECTED = 0x68;
constexpr bool    ALLOW_UNEXPECTED_WHOAMI = true;

// ---------- Penanganan error sensor ----------
constexpr uint8_t  SENSOR_FAIL_THRESHOLD = 5;
constexpr uint32_t SENSOR_REINIT_MS      = 500;
constexpr uint32_t SENSOR_WARMUP_MS      = 50;
constexpr uint8_t  TCA_FAIL_RECOVER      = 3;
constexpr uint32_t BUS_RECOVER_MIN_MS    = 1000;
constexpr uint32_t SENSOR_PROBE_MS       = 1000; // probe kesehatan sensor saat idle

// ---------- ESP-NOW ----------
constexpr uint8_t ESPNOW_CHANNEL = 1;                                        // harus sama di A dan B
constexpr uint8_t MAC_SELF[6] = {0x7C, 0xE8, 0xB1, 0xA7, 0x76, 0x30};        // Device A
constexpr uint8_t MAC_PEER[6] = {0x44, 0xBD, 0x8D, 0x71, 0x37, 0xC0};        // Device B
constexpr uint8_t  DEFAULT_FRAMES_PER_PKT = 2;
constexpr uint32_t A_LINK_TIMEOUT_MS      = 3000;  // tidak mendengar B selama ini -> stop streaming
constexpr uint32_t HEARTBEAT_INTERVAL_MS  = 1000;

// ---------- Debug ----------
constexpr uint32_t STAT_INTERVAL_MS     = 1000;
constexpr uint32_t IDLE_STATUS_MS       = 5000;
constexpr uint16_t PRINT_EVERY_N_FRAMES = 10;
