#pragma once
// Signova - protokol ESP-NOW Device A <-> B (v1). File ini HARUS identik di folder DeviceA dan DeviceB.
// Semua field little-endian (native ESP32). Struktur packed; akses data masuk lewat memcpy.
#include <stdint.h>

constexpr uint8_t  PROTO_VER           = 1;
constexpr uint8_t  PROTO_FINGERS       = 5;
constexpr uint8_t  MAX_FRAMES_PER_PKT  = 3;     // 16 + 3*60 = 196 B (< 250 B)
constexpr uint16_t ESPNOW_MAX_PAYLOAD  = 250;

enum MsgType : uint8_t { MSG_SENSOR_DATA = 1, MSG_HEARTBEAT = 2, MSG_CMD = 3, MSG_ACK = 4 };
enum CmdId   : uint8_t { CMD_START = 1, CMD_STOP = 2, CMD_PING = 3 };
enum AckStatus : uint8_t { ACK_OK = 0, ACK_BAD_PARAM = 1 };
enum DevState : uint8_t { DEV_IDLE = 0, DEV_STREAMING = 1 };

enum SensorFlags : uint8_t {
  FLAG_SENSOR_FAULT       = 0x01,  // ada sensor tidak valid pada >=1 frame di paket ini
  FLAG_TX_FAIL_SINCE_LAST = 0x02,  // A mencatat kegagalan kirim sejak paket sebelumnya
  FLAG_PARTIAL_BATCH      = 0x04   // paket berisi frame lebih sedikit dari n_frames yang diminta
};

#pragma pack(push, 1)
struct PktHeader {          // 16 B
  uint8_t  ver;
  uint8_t  type;            // MSG_SENSOR_DATA
  uint8_t  stream_id;       // naik setiap START
  uint8_t  flags;           // SensorFlags
  uint8_t  n_frames;        // jumlah frame pada paket ini
  uint8_t  ok_mask;         // bit i = jari i valid pada SEMUA frame di paket (AND)
  uint32_t frame_index;     // indeks frame pertama sejak START (waktu kanonik = index / rate)
  uint32_t t_us;            // micros() A saat frame pertama (untuk cek jitter saja)
  uint16_t tx_drop;         // kegagalan kirim kumulatif di A (modulo 65536)
};
struct FramePayload {       // 60 B: 5 jari x (ax,ay,az,gx,gy,gz) int16 mentah
  int16_t v[PROTO_FINGERS][6];
};
struct SensorPacket {
  PktHeader    h;
  FramePayload f[MAX_FRAMES_PER_PKT];
};
struct HeartbeatPkt {       // 12 B, A -> B, 1 Hz
  uint8_t  ver, type;       // MSG_HEARTBEAT
  uint8_t  state;           // DevState
  uint8_t  stream_id;
  uint8_t  ok_mask;         // status sensor saat ini (state == OK)
  uint8_t  last_cmd_seq;
  uint16_t tx_drop;
  uint32_t uptime_ms;
};
struct CmdPkt {             // 8 B, B -> A
  uint8_t  ver, type;       // MSG_CMD
  uint8_t  cmd;             // CmdId
  uint8_t  cmd_seq;
  uint8_t  stream_id;       // CMD_START: id stream baru
  uint8_t  n_frames;        // CMD_START: frame per paket (1..MAX_FRAMES_PER_PKT)
  uint16_t rate_hz;         // CMD_START: harus sama dengan sample rate A
};
struct AckPkt {             // 8 B, A -> B
  uint8_t  ver, type;       // MSG_ACK
  uint8_t  cmd;
  uint8_t  cmd_seq;
  uint8_t  status;          // AckStatus
  uint8_t  stream_id;
  uint8_t  ok_mask;
  uint8_t  reserved;
};
#pragma pack(pop)

static_assert(sizeof(PktHeader) == 16, "PktHeader harus 16 B");
static_assert(sizeof(FramePayload) == 60, "FramePayload harus 60 B");
static_assert(sizeof(SensorPacket) == 196, "SensorPacket maksimal 196 B");
static_assert(sizeof(HeartbeatPkt) == 12, "HeartbeatPkt harus 12 B");
static_assert(sizeof(CmdPkt) == 8, "CmdPkt harus 8 B");
static_assert(sizeof(AckPkt) == 8, "AckPkt harus 8 B");
static_assert(sizeof(SensorPacket) <= ESPNOW_MAX_PAYLOAD, "melebihi batas ESP-NOW");
