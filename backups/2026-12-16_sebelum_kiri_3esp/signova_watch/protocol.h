#pragma once
// Signova watch <-> phone BLE protocol v1 (both watches, same layout).
// Full description: README.md section "Protokol BLE". All multi-byte fields little-endian.
// Pure C++ (no Arduino), unit-tested on the PC.
#include <stdint.h>
#include <string.h>

namespace proto {

constexpr uint8_t VERSION = 1;

// GATT (one service per watch; the phone may connect to both watches at once)
#define SIGNOVA_SVC_UUID   "53494e4f-5641-4f00-8000-000000000100"
#define SIGNOVA_CMD_UUID   "53494e4f-5641-4f00-8000-000000000101"   // write (with response)
#define SIGNOVA_FRAME_UUID "53494e4f-5641-4f00-8000-000000000102"   // notify: FramePkt 50 Hz
#define SIGNOVA_EVENT_UUID "53494e4f-5641-4f00-8000-000000000103"   // notify: ACK/STATUS/BUTTON/...

constexpr uint8_t N_SENSORS = 6;   // palm, thumb, index, middle, ring, pinky

enum Side : uint8_t { SIDE_LEFT = 0, SIDE_RIGHT = 1 };
enum FusionMode : uint8_t { FUSION_MAHONY = 0, FUSION_DMP = 1 };

// ---- commands (phone -> watch): [cmd u8][seq u8][payload]
enum Cmd : uint8_t {
  CMD_HELLO = 0x01,         // -> EV_HELLO + ACK
  CMD_PING = 0x02,          // -> EV_PONG (device micros), no ACK
  CMD_GET_STATUS = 0x03,    // -> EV_STATUS + ACK
  CMD_STREAM_START = 0x04,  // needs MTU >= MIN_MTU and FRAME subscribed
  CMD_STREAM_STOP = 0x05,
  CMD_GYRO_CAL = 0x06,      // keep the hand still ~1 s -> EV_GYRO_CAL
  CMD_SET_TIME = 0x07,      // [epoch_utc_s u32][tz_offset_min i16]
  // right watch only
  CMD_DISPLAY_TEXT = 0x20,  // [flags][utf8 text <= MAX_TEXT]; flags bit0 = show "B1 YA / B2 BUKAN"
  CMD_PLAY = 0x30,          // [flags bit0 append][n][n x u16 track id]  (/MP3/NNNN.mp3)
  CMD_AUDIO_STOP = 0x31,
  CMD_SET_VOLUME = 0x32,    // [0..30]
};

enum AckStatus : uint8_t {
  ACK_OK = 0, ACK_BAD_PARAM = 1, ACK_BAD_STATE = 2, ACK_UNSUPPORTED = 3,
  ACK_MTU_TOO_SMALL = 4, ACK_UNKNOWN_CMD = 5, ACK_QUEUE_FULL = 6, ACK_NOT_SUBSCRIBED = 7,
};

// ---- events (watch -> phone, EVENT characteristic): [type u8][seq u8][payload]
enum Event : uint8_t {
  EV_ACK = 0x81,       // [cmd][status]         (seq = command seq)
  EV_STATUS = 0x82,    // StatusPayload, 1 Hz while connected + on change
  EV_BUTTON = 0x83,    // [button 1|2][kind 1 short, 2 long]
  EV_AUDIO = 0x84,     // [state 1 started, 2 done, 3 error, 4 stopped][track id u16][reason u8 (AudioReason)]
  EV_HELLO = 0x85,     // HelloPayload
  EV_PONG = 0x86,      // [t_us u32]            (seq = command seq)
  EV_GYRO_CAL = 0x87,  // [result 0 ok, 1 moved, 2 no sensor][ok_mask]
};
enum ButtonKind : uint8_t { BTN_SHORT = 1, BTN_LONG = 2 };
enum AudioState : uint8_t { AUD_STARTED = 1, AUD_DONE = 2, AUD_ERROR = 3, AUD_STOPPED = 4 };
// reason of AUD_ERROR: 1..9 = DFPlayer error code (6 = file not found, 8 = SD card failed), or:
enum AudioReason : uint8_t { AUDR_NONE = 0, AUDR_NO_ANSWER = 20, AUDR_NOT_STARTED = 21, AUDR_TIMEOUT = 22 };
enum GyroCalResult : uint8_t { CAL_OK = 0, CAL_MOVED = 1, CAL_NO_SENSOR = 2 };

// FramePkt.flags
enum FrameFlags : uint8_t {
  FF_GYRO_BIAS_OK = 0x01,   // gyro bias calibrated since boot
  FF_FUSION_DMP = 0x02,     // quaternions from DMP (else Mahony on the ESP32)
  FF_CALIBRATING = 0x04,    // gyro calibration in progress (hand should be still)
  FF_SENSOR_RESET = 0x08,   // >= 1 sensor re-initialised since the previous frame (its yaw restarted)
};

// Units of the int16 fields
constexpr float QUAT_UNITS = 16384.0f;   // q = value / 16384
constexpr float GYRO_UNITS = 500.0f;     // rad/s = value / 500   (range +-65 rad/s)
constexpr float ACC_UNITS = 100.0f;      // m/s^2 = value / 100   (range +-327 m/s^2)

constexpr uint8_t PKT_FRAME = 0x10;
constexpr uint8_t MAX_TEXT = 120;
constexpr uint8_t MAX_PLAY_IDS = 16;

#pragma pack(push, 1)
struct FramePkt {          // 70 B
  uint8_t type;            // PKT_FRAME
  uint8_t flags;           // FrameFlags
  uint16_t seq;            // +1 per frame (50 Hz), wraps; gap = lost frames
  uint32_t t_us;           // device micros() of the sample (for 2-watch alignment, see PING)
  int16_t q[N_SENSORS][4]; // absolute quaternion (w,x,y,z) per sensor, contract axes, body->world
  int16_t gyro[3];         // palm angular velocity, palm sensor frame, bias removed
  int16_t acc[3];          // palm accelerometer incl. gravity, palm sensor frame
  uint8_t ok_mask;         // bit i = sensor i valid in this frame (0 palm .. 5 pinky)
  uint8_t reserved;
};
struct StatusPayload {     // 24 B
  uint8_t side;            // Side
  uint8_t fusion;          // FusionMode
  uint8_t ok_mask;         // sensors currently healthy
  uint8_t state;           // bit0 streaming, bit1 gyro bias ok, bit2 calibrating, bit3 time set, bit4 audio playing
  uint16_t mtu;
  uint16_t reserved;
  uint32_t uptime_s;
  uint32_t frames_sent;
  uint32_t notify_fail;    // frames not delivered (BLE buffer full)
  uint32_t sample_overrun; // sensor cycles skipped (bus busy / late)
};
struct HelloPayload {      // 16 B
  uint8_t proto_ver;
  uint8_t side;
  uint8_t fw_major, fw_minor;
  uint8_t fusion;
  uint8_t n_sensors;
  uint16_t rate_hz;        // frame rate (50)
  uint16_t caps;           // bit0 buttons, bit1 OLED, bit2 DFPlayer
  uint16_t gyro_units;     // 500
  uint16_t acc_units;      // 100
  uint8_t acc_fs_g;        // accelerometer full scale (8 Mahony, 2 DMP)
  uint8_t min_mtu;
};
#pragma pack(pop)

static_assert(sizeof(FramePkt) == 70, "FramePkt must be 70 B");
static_assert(sizeof(StatusPayload) == 24, "StatusPayload must be 24 B");
static_assert(sizeof(HelloPayload) == 16, "HelloPayload must be 16 B");

constexpr uint16_t ATT_OVERHEAD = 3;
constexpr uint16_t MIN_MTU = sizeof(FramePkt) + ATT_OVERHEAD;   // 73

enum Caps : uint16_t { CAP_BUTTONS = 1, CAP_OLED = 2, CAP_DFPLAYER = 4 };

}  // namespace proto
