#pragma once
// Signova Device B (Main Unit) - firmware lengkap
// Target: XIAO ESP32-S3, Arduino-ESP32 core 3.1.1. Arduino IDE: USB CDC On Boot = Enabled, PSRAM = OPI PSRAM.
// Library tambahan: NimBLE-Arduino (seri 2.x) dan U8g2.
#include <Arduino.h>
#include "app_protocol.h"

// ---------- OLED 1.3" (pilih SATU; kebanyakan modul 1.3" memakai SH1106) ----------
#define OLED_CONTROLLER_SH1106
// #define OLED_CONTROLLER_SSD1306

// ---------- Saklar fitur (untuk mengisolasi masalah / bisect). false = modul tidak diinisialisasi ----------
constexpr bool ENABLE_DISPLAY       = true;
constexpr bool ENABLE_LOCAL_SENSORS = true;
constexpr bool ENABLE_PLAYBACK      = true;
constexpr bool ENABLE_AUDIO         = true;
constexpr bool ENABLE_BLE           = true;

// ---------- Koeksistensi radio: ESP-NOW dan BLE berbagi SATU radio 2,4 GHz ----------
constexpr int      COEX_PREFERENCE  = 1;     // 0 seimbang, 1 utamakan Wi-Fi/ESP-NOW, 2 utamakan BLE (eksperimen; dampak ke BLE belum diukur)
constexpr uint16_t BLE_ADV_MIN_INT  = 800;   // interval iklan BLE, satuan 0,625 ms -> 500 ms (makin jarang makin sedikit mengganggu ESP-NOW)
constexpr uint16_t BLE_ADV_MAX_INT  = 1200;  // 750 ms

// ---------- ESP-NOW ----------
constexpr uint8_t ESPNOW_CHANNEL = 1;                                        // harus sama di A dan B
constexpr uint8_t MAC_SELF[6] = {0x44, 0xBD, 0x8D, 0x71, 0x37, 0xC0};        // Device B
constexpr uint8_t MAC_PEER[6] = {0x7C, 0xE8, 0xB1, 0xA7, 0x76, 0x30};        // Device A

// ---------- Pin (nomor GPIO; XIAO ESP32-S3: D0=1 D1=2 D2=3 D3=4 D4=5 D5=6 D6=43 D7=44 D8=7 D9=8 D10=9) ----------
constexpr int PIN_BTN1     = 1;    // D0, ke GND, INPUT_PULLUP
constexpr int PIN_BTN2     = 2;    // D1, ke GND, INPUT_PULLUP
constexpr int PIN_DFP_BUSY = 4;    // D3, BUSY DFPlayer (LOW = memutar)
constexpr int PIN_I2C_SDA  = 5;    // D4, OLED
constexpr int PIN_I2C_SCL  = 6;    // D5, OLED
constexpr int PIN_DFP_TX   = 43;   // D6, TX ESP32 -> RX DFPlayer (lewat resistor 1k)
constexpr int PIN_DFP_RX   = 44;   // D7, RX ESP32 <- TX DFPlayer
constexpr int PIN_I2S_BCLK = 7;    // D8, INMP441 SCK
constexpr int PIN_I2S_WS   = 8;    // D9, INMP441 WS
constexpr int PIN_I2S_DIN  = 9;    // D10, INMP441 SD
// D2 (GPIO3) tidak dipakai: strapping pin.

// ---------- Sensor lokal Device B: 5x MPU6050 lewat TCA9548A, BERBAGI bus I2C dengan OLED ----------
// Alamat tidak bentrok: OLED 0x3C (sisi hulu), TCA 0x70, tiap MPU 0x68 di balik channel TCA sendiri.
constexpr int      PIN_TCA_RESET   = -1;        // D2/GPIO3 adalah strapping pin -> RESET TCA tidak dihubungkan. Isi nomor GPIO jika dihubungkan.
constexpr uint32_t I2C_CLOCK_HZ    = 400000;
constexpr uint16_t I2C_TIMEOUT_MS  = 5;
constexpr uint8_t  TCA_ADDR        = 0x70;
constexpr uint8_t  MPU_ADDR        = 0x68;
constexpr uint8_t  NUM_FINGERS     = 5;
// Jari 1 (jempol) ... jari 5 (kelingking) -> channel TCA. SESUAIKAN dengan wiring (jalankan perintah Serial 'c' untuk memindai).
constexpr uint8_t  FINGER_TCA_CH[NUM_FINGERS] = {7, 6, 5, 4, 3};
constexpr uint16_t SAMPLE_RATE_HZ   = 100;
constexpr uint32_t SAMPLE_PERIOD_US = 1000000UL / SAMPLE_RATE_HZ;
constexpr uint8_t  MPU_DLPF_CFG = 3;            // ~44 Hz
constexpr uint8_t  MPU_ACCEL_FS = 1;            // ±4g   (harus sama dengan Device A agar data dua tangan sebanding)
constexpr uint8_t  MPU_GYRO_FS  = 1;            // ±500 dps
constexpr uint8_t  MPU_WHOAMI_EXPECTED = 0x68;
constexpr bool     ALLOW_UNEXPECTED_WHOAMI = true;
constexpr uint8_t  SENSOR_FAIL_THRESHOLD = 5;
constexpr uint32_t SENSOR_REINIT_MS      = 500;
constexpr uint32_t SENSOR_WARMUP_MS      = 50;
constexpr uint8_t  TCA_FAIL_RECOVER      = 3;
constexpr uint32_t BUS_RECOVER_MIN_MS    = 1000;
constexpr uint32_t SENSOR_PROBE_MS       = 1000;
constexpr uint8_t  LOCAL_FRAMES_PER_NOTE = 2;   // frame per notifikasi BLE sumber B (maks 3)
constexpr uint8_t  LOCAL_NOTE_QUEUE_LEN  = 12;
constexpr uint32_t I2C_LOCK_TIMEOUT_MS   = 5;   // sampling menunggu bus maksimal ini (OLED mengirim per baris ±3 ms)
constexpr uint32_t SENSOR_TASK_STACK     = 4096;
constexpr UBaseType_t SENSOR_TASK_PRIO   = 6;

static_assert(SAMPLE_RATE_HZ == APP_SENSOR_RATE_HZ, "rate sensor harus sama dengan protokol aplikasi");

// ---------- Stream parameter ke Device A ----------
constexpr uint8_t  DEFAULT_FRAMES_PER_PKT = 2;
constexpr uint16_t DEFAULT_RATE_HZ        = 100;

// ---------- Deteksi koneksi & perintah ESP-NOW ----------
constexpr uint32_t A_TIMEOUT_STREAM_MS  = 300;
constexpr uint32_t A_TIMEOUT_IDLE_MS    = 3000;
constexpr uint32_t PING_INTERVAL_MS     = 1000;
constexpr uint32_t CMD_RETRY_MS         = 100;
constexpr uint8_t  CMD_MAX_TRIES        = 3;
constexpr uint32_t START_RETRY_GUARD_MS = 2000;

// ---------- BLE ----------
#define BLE_DEVICE_NAME "Signova-B"
constexpr uint16_t BLE_PREFERRED_MTU = 517;
constexpr uint16_t BLE_CONN_MIN_INT  = 12;   // satuan 1,25 ms -> 15 ms (iOS menolak < 15 ms; Android boleh lebih kecil)
constexpr uint16_t BLE_CONN_MAX_INT  = 24;   // 30 ms
constexpr uint16_t BLE_CONN_LATENCY  = 0;
constexpr uint16_t BLE_CONN_TIMEOUT  = 400;  // satuan 10 ms -> 4 s

// ---------- Audio input (INMP441) ----------
constexpr int      MIC_GAIN_SHIFT        = 3;   // penguatan 2^n (0..6). Mulai 3 (x8); sesuaikan dengan uji suara
constexpr uint8_t  MIC_STARTUP_DISCARD   = 6;   // chunk (20 ms) dibuang setelah clock mulai (mic butuh settle)
constexpr uint8_t  AUDIO_QUEUE_LEN       = 24;  // ±0,5 s
constexpr uint32_t AUDIO_TASK_STACK      = 4096;
constexpr UBaseType_t AUDIO_TASK_PRIO    = 5;

// ---------- Audio output (DFPlayer) ----------
constexpr uint32_t DFP_BAUD              = 9600;
constexpr bool     DFP_USE_BUSY_PIN      = true;
constexpr uint8_t  DFP_DEFAULT_VOLUME    = 20;   // 0..30
constexpr uint32_t DFP_BOOT_WAIT_MS      = 1500; // DFPlayer butuh waktu inisialisasi setelah daya
constexpr uint32_t MIC_MUTE_TAIL_MS      = 300;  // mic tetap di-mute sesudah playback selesai (cegah gema)
constexpr uint32_t PLAYBACK_TASK_STACK   = 4096;
constexpr UBaseType_t PLAYBACK_TASK_PRIO = 3;

// ---------- Gateway task ----------
constexpr uint8_t  RX_QUEUE_LEN       = 16;
constexpr uint8_t  USER_CMD_QUEUE_LEN = 8;
constexpr uint32_t GATEWAY_STACK      = 10240;
constexpr UBaseType_t GATEWAY_PRIO    = 4;
constexpr uint32_t STATUS_INTERVAL_MS = 1000;
constexpr uint32_t UI_PUBLISH_MS      = 100;

// ---------- Jam ----------
constexpr uint32_t CLOCK_IDLE_RETURN_MS = 45000;  // tanpa ponsel & tanpa aktivitas: kembali ke jam. 0 = nonaktif
constexpr uint32_t CLOCK_DIM_AFTER_MS   = 30000;  // layar jam meredup setelah tanpa aktivitas (hemat/anti burn-in)
constexpr uint8_t  CLOCK_DIM_CONTRAST   = 8;
constexpr uint8_t  CLOCK_FULL_CONTRAST  = 255;
constexpr uint32_t PEEK_MS              = 3000;   // B2 pendek pada jam: panel info singkat
constexpr uint32_t CLOCK_BANNER_MS      = 8000;   // teks dari aplikasi muncul sebagai banner di layar jam

// ---------- UI ----------
constexpr uint16_t BUTTON_DEBOUNCE_MS = 25;
constexpr uint16_t BUTTON_LONG_MS     = 800;
constexpr uint32_t UI_FRAME_MS        = 100;     // render maks 10x/detik
constexpr uint32_t ERROR_SHOW_MS      = 4000;

// ---------- Debug ----------
constexpr uint32_t STAT_INTERVAL_MS     = 2000;
constexpr uint32_t SLOW_IA_US           = 40000;
constexpr uint16_t PRINT_EVERY_N_FRAMES = 10;
