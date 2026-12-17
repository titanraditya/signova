#pragma once
// Signova - protokol GATT Device B <-> aplikasi Android (v1).
// Semua field little-endian. Struktur packed; akses data masuk lewat memcpy.
// Dokumen lengkap: docs/Signova_BLE_Protocol.md
#include <stdint.h>

constexpr uint8_t  APP_PROTO_VER        = 1;
constexpr uint8_t  FW_VER_MAJOR         = 0;
constexpr uint8_t  FW_VER_MINOR         = 1;
constexpr uint16_t APP_MIN_MTU          = 185;   // B menolak streaming jika MTU hasil negosiasi lebih kecil
constexpr uint8_t  APP_MAX_PLAYLIST     = 32;
constexpr uint8_t  APP_MAX_TEXT         = 160;   // byte UTF-8 per DISPLAY_TEXT / PLAY_TEXT
constexpr uint16_t APP_SENSOR_RATE_HZ   = 100;
constexpr uint16_t APP_AUDIO_RATE_HZ    = 16000;
constexpr uint8_t  APP_AUDIO_CHUNK_MS   = 20;
constexpr uint16_t APP_AUDIO_CHUNK_SAMPLES = 320;
constexpr uint8_t  APP_AUDIO_ADPCM_BYTES   = 160;
constexpr uint8_t  APP_VOLUME_MAX       = 30;

#define SIGNOVA_UUID_SERVICE "53494e4f-5641-4f00-8000-000000000001"
#define SIGNOVA_UUID_COMMAND "53494e4f-5641-4f00-8000-000000000002"   // Write (with response), app -> B
#define SIGNOVA_UUID_EVENT   "53494e4f-5641-4f00-8000-000000000003"   // Notify: ACK, STATUS, EVENT, PONG, HELLO
#define SIGNOVA_UUID_SENSOR  "53494e4f-5641-4f00-8000-000000000004"   // Notify: data sensor
#define SIGNOVA_UUID_AUDIO   "53494e4f-5641-4f00-8000-000000000005"   // Notify: audio ADPCM

// ---- Perintah app -> B (karakteristik COMMAND): [type][seq][payload...]
enum AppCmd : uint8_t {
  ACMD_HELLO        = 0x01,  // [app_proto_ver]
  ACMD_SET_MODE     = 0x02,  // [mode]
  ACMD_PING         = 0x03,  // []
  ACMD_GET_STATUS   = 0x04,  // []
  ACMD_SET_TIME     = 0x05,  // [epoch_utc_s u32][ms u16][tz_offset_min i16]  sinkronisasi jam; kirim segera setelah HELLO
  ACMD_SENSOR_START = 0x10,  // [flags: bit0 = recording][sources: bit0 = Device A, bit1 = sensor lokal B; default 3]
  ACMD_SENSOR_STOP  = 0x11,  // []
  ACMD_MIC_START    = 0x12,  // [flags: bit0 = recording]
  ACMD_MIC_STOP     = 0x13,  // []
  ACMD_DISPLAY_TEXT = 0x20,  // [flags: bit0 = append][utf8 text]
  ACMD_PLAY_IDS     = 0x30,  // [flags: bit0 = append][n][id u16 x n]
  ACMD_PLAY_STOP    = 0x31,  // []
  ACMD_SET_VOLUME   = 0x32,  // [0..30]
  ACMD_PLAY_TEXT    = 0x33   // [flags: bit0 = append][utf8 text]  (dicocokkan ke vocabulary di firmware)
};

// ---- Pesan B -> app (karakteristik EVENT): [type][seq][payload...]
enum AppMsg : uint8_t {
  AEV_ACK    = 0x81,  // seq = seq perintah; payload [cmd][status]
  AEV_STATUS = 0x82,  // StatusPayload
  AEV_EVENT  = 0x83,  // [code][a][b u16]
  AEV_PONG   = 0x84,  // seq = seq PING
  AEV_HELLO  = 0x85   // HelloPayload
};

enum AppStatus : uint8_t {
  AST_OK = 0, AST_BAD_PARAM = 1, AST_BAD_STATE = 2, AST_BUSY_RECORDING = 3, AST_MTU_TOO_SMALL = 4,
  AST_UNKNOWN_CMD = 5, AST_NOT_READY = 6, AST_QUEUE_FULL = 7, AST_NOT_SUBSCRIBED = 9
};

enum SensorSource : uint8_t { SRC_A = 0, SRC_B = 1 };            // field `source` pada notifikasi sensor
constexpr uint8_t SRCMASK_A = 1, SRCMASK_B = 2, SRCMASK_ALL = 3;

enum StreamMode : uint8_t { SMODE_IDLE = 0 /* = tampilan JAM */, SMODE_GESTURE = 1, SMODE_VOICE = 2, SMODE_BOTH = 3 };

enum AppEvent : uint8_t {
  EV_BTN_REQUEST_STOP = 1,  // a: 1 = gesture recording, 2 = voice recording. App memutuskan apakah berhenti.
  EV_MODE_CHANGED     = 2,  // a = mode
  EV_STREAM_CHANGED   = 3,  // a: bit0 sensor, bit1 mic, bit2 rec gesture, bit3 rec voice
  EV_LINK_A           = 4,  // a: 0 NEVER, 1 CONNECTED, 2 STREAMING, 3 LOST
  EV_PLAY_STARTED     = 5,  // b = id
  EV_PLAY_DONE        = 6,  // a: 0 selesai, 1 dihentikan
  EV_PLAY_ERROR       = 7,  // a: 1 tidak mulai (file hilang?), 2 timeout, 3 error DFPlayer; b = id
  EV_PLAY_UNKNOWN     = 8,  // a = jumlah kata tidak dikenal
  EV_MIC_MUTE         = 9,  // a: 1 = mic di-mute (playback), 0 = aktif
  EV_ERROR            = 10, // a = kode (lihat dokumen)
  EV_SYNC             = 11  // a: 1 sinkron presisi, 0 tidak presisi, 2 hanya B; b = RTT START ke A dalam satuan 10 us
};

enum SensorNoteFlags : uint8_t {
  SNF_FAULT = 0x01,         // minimal satu sensor tidak valid di paket ini (lihat ok_mask)
  SNF_TX_FAIL = 0x02,       // Device A mencatat kegagalan kirim sejak paket sebelumnya
  SNF_PARTIAL = 0x04,       // paket berisi frame lebih sedikit dari biasanya
  SNF_GAP_BEFORE = 0x08,    // B mendeteksi frame hilang tepat sebelum paket ini (A -> B)
  SNF_STREAM_START = 0x10   // paket pertama stream_id baru
};
enum AudioFlags : uint8_t {
  AUF_MUTED = 0x01,         // mic di-mute (speaker aktif): paket tanpa data, anggap hening 20 ms
  AUF_OVERRUN = 0x02,       // ada chunk dibuang di B sebelum chunk ini
  AUF_CLIPPED = 0x04,      // sinyal terpotong (gain terlalu besar)
  AUF_START = 0x08          // chunk pertama setelah MIC_START
};
enum StatusFlags : uint8_t {
  STF_SENSOR = 0x01, STF_MIC = 0x02, STF_MIC_MUTED = 0x04, STF_REC_GESTURE = 0x08,
  STF_REC_VOICE = 0x10, STF_PLAYING = 0x20, STF_TIME_SYNCED = 0x40
};
enum Caps : uint16_t { CAP_SENSOR = 1, CAP_MIC = 2, CAP_OLED = 4, CAP_DFPLAYER = 8, CAP_VOCAB_TEXT = 16, CAP_LOCAL_SENSORS = 32, CAP_CLOCK = 64 };

#pragma pack(push, 1)
struct SensorNoteHdr {      // 11 B, diikuti n_frames x 60 B (5 jari x ax,ay,az,gx,gy,gz int16 mentah)
  uint8_t  source;          // SensorSource: 0 = Device A (lewat ESP-NOW), 1 = sensor lokal Device B
  uint8_t  stream_id;
  uint8_t  flags;           // SensorNoteFlags
  uint8_t  n_frames;
  uint8_t  ok_mask;         // bit i = jari i valid di SEMUA frame paket
  uint32_t frame_index;     // indeks frame pertama sejak START (waktu = index / 100 Hz)
  uint16_t dropped_b;       // frame sumber ini yang dibuang B karena BLE macet sejak notifikasi sebelumnya
};
struct AudioChunkHdr {      // 6 B, diikuti 160 B IMA-ADPCM (kecuali AUF_MUTED: tanpa data)
  uint16_t seq;             // naik 1 per chunk (20 ms)
  uint8_t  flags;           // AudioFlags
  uint8_t  step_index;      // status dekoder awal chunk
  int16_t  predictor;       // status dekoder awal chunk
};
struct StatusPayload {      // 29 B
  uint8_t  mode;
  uint8_t  flags;           // StatusFlags
  uint8_t  link_a;
  uint8_t  a_ok_mask;
  uint8_t  play_queue;
  uint8_t  volume;
  uint16_t mtu;
  uint32_t uptime_s;
  uint32_t frames_lost_a;       // frame hilang A -> B pada stream aktif
  uint32_t frames_dropped_b;    // frame dibuang di B (BLE macet), kumulatif
  uint32_t audio_overruns;      // chunk audio dibuang di B, kumulatif
  uint16_t a_tx_drop;
  uint8_t  stream_id;
  int8_t   rssi_a;
  uint8_t  b_ok_mask;       // status 5 sensor lokal Device B
};
struct HelloPayload {       // 15 B
  uint8_t  proto_ver, fw_major, fw_minor;
  uint16_t caps;
  uint16_t sensor_rate_hz;
  uint16_t audio_rate_hz;
  uint8_t  frames_per_note, chunk_ms, max_playlist, max_text;
  uint16_t vocab_count;
};
#pragma pack(pop)

static_assert(sizeof(SensorNoteHdr) == 11, "SensorNoteHdr harus 11 B");
static_assert(sizeof(AudioChunkHdr) == 6, "AudioChunkHdr harus 6 B");
static_assert(sizeof(StatusPayload) == 29, "StatusPayload harus 29 B");
static_assert(sizeof(HelloPayload) == 15, "HelloPayload harus 15 B");
