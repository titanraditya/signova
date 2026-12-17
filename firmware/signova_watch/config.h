#pragma once
// Signova watch firmware - configuration. Board: Seeed XIAO ESP32-S3, Arduino-ESP32 core 3.x.
// One sketch for both watches: choose the side below (or pass -DSIGNOVA_SIDE=... when building).
#include <Arduino.h>
#include "quat_math.h"
#include "protocol.h"

// ======================= 1. WHICH WATCH =======================
#define SIDE_LEFT_WATCH 0
#define SIDE_RIGHT_WATCH 1
#ifndef SIGNOVA_SIDE
#define SIGNOVA_SIDE SIDE_RIGHT_WATCH        // <-- change to SIDE_LEFT_WATCH for the left watch
#endif

// ======================= 2. FUSION MODE =======================
#define FUSION_MODE_MAHONY 0   // raw accel/gyro, Mahony filter on the ESP32 (default): accel +-8 g
#define FUSION_MODE_DMP 1      // MPU6050 DMP quaternion (library "MPU6050" by Electronic Cats): accel +-2 g
#ifndef FUSION_MODE
#define FUSION_MODE FUSION_MODE_MAHONY
#endif

constexpr uint8_t FW_MAJOR = 1, FW_MINOR = 1;

// ======================= 1b. LEFT GLOVE: THREE ESP32-C3 =======================
// The left glove is three ESP32-C3 with two MPU6050 each (AD0 GND = 0x68, AD0 3V3 = 0x69), BLE between them
// (node_proto.h): the HUB (ESP utama, BLE to the phone) and two NODES (ESP-A, ESP-B). Build: build.sh hub|nodeA|nodeB.
// The right watch keeps one XIAO ESP32-S3 + TCA9548A.
#define ROLE_HUB 0
#define ROLE_NODE 1
#ifndef SIGNOVA_ROLE
#define SIGNOVA_ROLE ROLE_HUB
#endif
#if SIGNOVA_SIDE == SIDE_LEFT_WATCH
#define IS_3ESP 1
#else
#define IS_3ESP 0
#endif
#if IS_3ESP && SIGNOVA_ROLE == ROLE_NODE
#define IS_NODE 1
#else
#define IS_NODE 0
#endif
#ifndef SIGNOVA_NODE_ID
#define SIGNOVA_NODE_ID 0                    // node build: 0 = node A, 1 = node B (build.sh sets it)
#endif
#define HAS_TCA (!IS_3ESP)
#if IS_3ESP && FUSION_MODE != FUSION_MODE_MAHONY
#error "Jam kiri (3 ESP) hanya mendukung FUSION_MODE_MAHONY (fusi di ESP utama dari data mentah)"
#endif

#if SIGNOVA_SIDE == SIDE_RIGHT_WATCH
constexpr bool IS_RIGHT = true;
#define HAS_BUTTONS 1
#define HAS_OLED 1
#define HAS_DFPLAYER 1
constexpr const char* BLE_NAME = "Signova-R";
#else
constexpr bool IS_RIGHT = false;
#define HAS_BUTTONS 0
#define HAS_OLED 0
#define HAS_DFPLAYER 0
constexpr const char* BLE_NAME = "Signova-L";
#endif

// ======================= 3. PINS =======================
#if IS_3ESP
// ESP32-C3 Super Mini (user 2026-12-16): the MPU6050 are wired to the pins printed SDA / SCL on the board.
constexpr int PIN_I2C_SDA = 8;     // GPIO8 "SDA" (also the blue on-board LED and a strapping pin: the I2C pull-ups keep it HIGH at boot)
constexpr int PIN_I2C_SCL = 9;     // GPIO9 "SCL" (also the BOOT button: do not press it while the bus is in use)
constexpr int PIN_LED = -1;        // the on-board LED shares GPIO8 with SDA -> not used as status LED
constexpr int PIN_TCA_RESET = -1;
#else
// Right watch: XIAO ESP32-S3 GPIO numbers
constexpr int PIN_I2C_SDA = 5;     // D4  -> TCA9548A SDA (+ OLED SDA on the right watch)
constexpr int PIN_I2C_SCL = 6;     // D5  -> TCA9548A SCL (+ OLED SCL)
constexpr int PIN_LED = 21;        // on-board user LED (active LOW)
constexpr int PIN_TCA_RESET = -1;  // D3 is used by DFPlayer BUSY on the right watch -> TCA RESET to 3V3
constexpr int PIN_BTN1 = 1;        // D0 -> button 1 -> GND (internal pull-up)
constexpr int PIN_BTN2 = 2;        // D1 -> button 2 -> GND
constexpr int PIN_DFP_BUSY = 4;    // D3 <- DFPlayer BUSY (LOW = playing); -1 = not wired
constexpr int PIN_DFP_TX = 43;     // D6 -> DFPlayer RX (through 1 kOhm)
constexpr int PIN_DFP_RX = 44;     // D7 <- DFPlayer TX
#endif

// ======================= 4. I2C, MULTIPLEXER, SENSORS =======================
constexpr uint32_t I2C_CLOCK_HZ = 400000;
constexpr uint16_t I2C_TIMEOUT_MS = 5;
constexpr uint8_t TCA_ADDR = 0x70;
constexpr uint8_t MPU_ADDR = 0x68;        // AD0 -> GND on every MPU6050
constexpr uint8_t OLED_ADDR = 0x3C;       // upstream of the TCA (not behind it)

// Sensor order is fixed by the data contract: 0 palm, 1 thumb, 2 index, 3 middle, 4 ring, 5 pinky.
// TCA channel per sensor. Right watch measured 2026-12-14 with tools/watch_check_gui.py (wiggle test, each finger
// 8-22x more motion than any other sensor; palm = the remaining sensor): palm 2, thumb 7, index 6, middle 5,
// ring 4, pinky 3 (reports/watch_check/kanan_20261214_155609.json). Left watch: measure again.
// LEFT (3 ESP): "channel" = physical sensor position instead of a TCA channel:
//   ch0 = hub 0x68, ch1 = hub 0x69, ch2 = node A 0x68, ch3 = node A 0x69, ch4 = node B 0x68, ch5 = node B 0x69.
// The mapping lives only in the hub firmware (nodes do not need re-flashing when it changes).
#if SIGNOVA_SIDE == SIDE_RIGHT_WATCH
constexpr uint8_t SENSOR_TCA_CH[proto::N_SENSORS] = {2, 7, 6, 5, 4, 3};
#else
// Left glove measured 2026-12-16 with tools/watch_check_gui.py (reports/watch_check/kiri_20261216_063004.json; wiggled
// finger 6.6-12x more motion than any other sensor): palm = hub 0x69, thumb = hub 0x68, index = A 0x69, middle = A 0x68,
// ring = B 0x69, pinky = B 0x68. Confirmed again 2026-12-16 22:09 after ESP-A was replaced (new MAC 44:b1:76:19:7d:d2):
// kiri_20261216_220903.json, wiggle 5-25x, same SENSOR_TCA_CH and AXIS_MAP proposed.
constexpr uint8_t SENSOR_TCA_CH[proto::N_SENSORS] = {1, 0, 3, 2, 5, 4};
#endif

// Axis mapping per sensor: contract axis (X, Y, Z) = sign * chip axis.  1 = +X chip, -2 = -Y chip, ...
// Contract (hand flat, palm down, fingers forward):  X = along the bone towards the fingertip,
// Z = out of the back of the hand / finger, Y = Z x X (towards the thumb on the RIGHT hand,
// towards the little finger on the LEFT hand - mirroring to "right-hand equivalent" happens in the app).
// Must be a proper rotation (det +1); the firmware refuses to start otherwise.
// Right watch 2026-12-14 (3-pose check): identity is right for all six. The thumb sensor sits ~45 deg rolled
// about its bone axis (thumb nail faces sideways) - not fixable in 90-deg steps; see CLAUDE.md (Fase 4/5).
#if IS_3ESP
// Left glove 2026-12-16 (same report; poses A flat + B fingers down): identity for five sensors. The thumb sensor
// sits ~58 deg rolled about its bone axis (chip +Y mostly up when the hand is flat): nearest 90-deg map below,
// ~32 deg residual roll (like the right thumb, see CLAUDE.md Fase 4/5). Pose C of the check was done with the
// THUMB side up instead of the little-finger side (all six sensors consistently opposite): check only, not used.
constexpr sq::AxisMap AXIS_MAP[proto::N_SENSORS] = {
  {{1, 2, 3}},   // palm
  {{1, -3, 2}},  // thumb
  {{1, 2, 3}},   // index
  {{1, 2, 3}},   // middle
  {{1, 2, 3}},   // ring
  {{1, 2, 3}},   // pinky
};
#else
constexpr sq::AxisMap AXIS_MAP[proto::N_SENSORS] = {
  {{1, 2, 3}},   // palm
  {{1, 2, 3}},   // thumb
  {{1, 2, 3}},   // index
  {{1, 2, 3}},   // middle
  {{1, 2, 3}},   // ring
  {{1, 2, 3}},   // pinky
};
#endif

// MPU6050 raw configuration (Mahony mode)
constexpr uint8_t MPU_DLPF_CFG = 3;      // accel 44 Hz / gyro 42 Hz bandwidth, internal rate 1 kHz
constexpr uint8_t MPU_ACCEL_FS = 2;      // 0=2g 1=4g 2=8g 3=16g
constexpr uint8_t MPU_GYRO_FS = 3;       // 0=250 1=500 2=1000 3=2000 deg/s
constexpr float ACC_LSB_PER_G = 16384.0f / (1 << MPU_ACCEL_FS);
constexpr float GYRO_LSB_PER_DPS = 131.0f / (1 << MPU_GYRO_FS);
constexpr float GRAVITY = 9.80665f;

// ======================= 5. TIMING =======================
constexpr uint16_t FRAME_RATE_HZ = 50;                 // output to phone / serial (data contract)
#if FUSION_MODE == FUSION_MODE_MAHONY
constexpr uint16_t SAMPLE_RATE_HZ = 100;               // sensor read + fusion rate
#else
constexpr uint16_t SAMPLE_RATE_HZ = 50;                // DMP FIFO rate (set to 50 Hz in fusion_dmp.cpp)
#endif
constexpr uint8_t SAMPLES_PER_FRAME = SAMPLE_RATE_HZ / FRAME_RATE_HZ;
constexpr uint32_t I2C_LOCK_TIMEOUT_MS = 4;            // sensor cycle skipped if the bus is busy longer

// ======================= 6. FUSION / GYRO BIAS =======================
constexpr float MAHONY_KP = 0.3f;                      // see tests: best tilt with ~3 m/s^2 hand accel
constexpr float MAHONY_KP_START = 5.0f;                // first 2 s after (re)init
constexpr float MAHONY_ACC_GATE = 0.15f;               // use accel only if |a| within 15 % of 1 g
constexpr float GYRO_CAL_SECONDS = 2.0f;               // window for gyro calibration (and auto-refinement)
// Stillness that tolerates the tremor of a hand wearing the glove (real glove 2026-12-14: std 0.4-1.1 deg/s):
constexpr float GYRO_STILL_STD = 0.035f;               // rad/s (2 deg/s): gyro std per axis
constexpr float GYRO_STILL_HALF_DIFF = 0.0105f;        // rad/s (0.6 deg/s): mean of 1st vs 2nd half
constexpr float GYRO_STILL_ACC_ANGLE = 0.0175f;        // rad (1 deg): gravity direction 1st vs 2nd half
constexpr float GYRO_STILL_ACC_TOL = 0.05f;            // |a| variation within 5 % of 1 g
constexpr uint8_t GYRO_CAL_BOOT_TRIES = 15;            // boot calibration retries (1 s each)
constexpr bool AUTO_BIAS_UPDATE = true;                // refine bias whenever a sensor is still for 1 s
constexpr float AUTO_BIAS_ALPHA = 0.3f;                // blend factor of that refinement

// ======================= 7. SENSOR HEALTH =======================
constexpr uint8_t SENSOR_FAIL_THRESHOLD = 5;           // consecutive failed reads -> DOWN
constexpr uint32_t SENSOR_RETRY_MS = 200;              // re-init attempt interval for a DOWN sensor (~0.1 ms bus each)

// ======================= 8. BUTTONS / DISPLAY / AUDIO (right watch) =======================
constexpr uint16_t BTN_DEBOUNCE_MS = 25;
constexpr uint16_t BTN_LONG_MS = 1000;
#define OLED_CONTROLLER_SH1106 1                       // 1 = SH1106 128x64, 0 = SSD1306 128x64
constexpr uint32_t OLED_TEXT_TIMEOUT_MS = 0;           // 0 = text from the app stays until replaced
constexpr uint8_t DFP_DEFAULT_VOLUME = 28;             // 0..30
constexpr uint32_t DFP_START_TIMEOUT_MS = 1500;        // BUSY must go LOW within this time
constexpr uint32_t DFP_TRACK_TIMEOUT_MS = 30000;
constexpr uint16_t AUDIO_LETTER_FIRST = 101;           // /MP3/0101.mp3 = "A" ... 0126 = "Z" (tools/audio_catalog.py)
constexpr uint32_t DFP_FINISH_IGNORE_MS = 200;         // "finished" this soon after PLAY = repeat of the previous one

// ======================= 8b. NODE LINK (left 3 ESP, BLE between the ESPs) =======================
// Hub: BLE central to node A + node B (names below) while staying a peripheral for the phone (3 connections).
constexpr const char* NODE_NAME[2] = {"Signova-LA", "Signova-LB"};
// Optional: pin the nodes of THIS glove by MAC (printed by each node at boot), e.g. "aa:bb:cc:dd:ee:ff".
// Empty = accept any node with the right name (fine while only one left glove is around).
constexpr const char* NODE_MAC[2] = {"", ""};
constexpr uint16_t NODE_CONN_MIN_INT = 6;              // x1.25 ms = 7.5 ms
constexpr uint16_t NODE_CONN_MAX_INT = 8;              // 10 ms
constexpr uint16_t NODE_SUPERVISION_TO = 200;          // x10 ms = 2 s
constexpr uint32_t NODE_ALIVE_MS = 300;                // node sensor stays valid (last orientation held) this long without samples
constexpr uint32_t NODE_FRAME_DELAY_MS = 100;          // hub frames show the hand as it was this long ago, so the
                                                       // late BLE samples of the nodes are there: all six sensors
                                                       // are interpolated to the SAME instant (FramePkt.t_us)
constexpr uint32_t NODE_BOOT_WAIT_MS = 8000;           // hub boot gyro calibration waits this long for the nodes
constexpr uint8_t NODE_QUEUE_LEN = 64;                 // samples buffered per node (640 ms)

// ======================= 9. BLE =======================
constexpr uint16_t BLE_MTU = 247;
constexpr uint16_t BLE_CONN_MIN_INT = 6;               // x1.25 ms = 7.5 ms
constexpr uint16_t BLE_CONN_MAX_INT = 12;              // 15 ms
constexpr uint32_t STATUS_INTERVAL_MS = 1000;
