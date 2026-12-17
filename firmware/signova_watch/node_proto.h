#pragma once
// LEFT glove built from three ESP32-C3 (README "Jam kiri 3 ESP"): BLE between the ESPs, no extra wires.
//   node A (2 MPU6050) --BLE notify--> hub (2 MPU6050, BLE central + peripheral) --BLE FramePkt--> phone
//   node B (2 MPU6050) --BLE notify--/
// Nodes sample their two MPU6050 (0x68 = AD0 GND, 0x69 = AD0 3V3) at 100 Hz and send the RAW registers, two
// samples per notification (50 Hz). All fusion (Mahony, gyro bias, accelerometer calibration) runs on the hub,
// so the phone protocol (protocol.h), the app and the PC tools are unchanged.
// Pure C++ (no Arduino), unit-tested on the PC (tests/test_watch.cpp).
#include <stdint.h>
#include <string.h>

namespace nproto {

#define SIGNOVA_NODE_SVC_UUID  "53494e4f-5641-4f00-8000-000000000200"
#define SIGNOVA_NODE_DATA_UUID "53494e4f-5641-4f00-8000-000000000201"   // notify: NodePkt

constexpr uint8_t VERSION = 1;
constexpr uint8_t PKT_NODE = 0x20;
constexpr uint8_t N_PER_NODE = 2;        // sensor 0 = MPU at 0x68, sensor 1 = 0x69
constexpr uint8_t SAMPLES_PER_PKT = 2;   // 100 Hz sampling, 50 Hz notifications
constexpr uint8_t N_NODES = 2;           // node A (id 0), node B (id 1)
constexpr uint32_t SAMPLE_PERIOD_US = 10000;
constexpr uint32_t MIN_LATENCY_US = 2000;   // assumed latency of the fastest packets (radio + stack)

#pragma pack(push, 1)
struct NodePkt {                          // 60 B
  uint8_t type;                           // PKT_NODE
  uint8_t version;                        // VERSION
  uint8_t node_id;                        // 0 = A, 1 = B
  uint8_t valid;                          // bit (k*2 + s): sample k of sensor s read OK
  uint16_t seq;                           // +1 per packet; sample index = seq * SAMPLES_PER_PKT + k
  uint8_t reset;                          // bit s: sensor s re-initialised by the node since the previous packet
  uint8_t reserved;
  uint32_t t_us;                          // node micros() of sample 0 (latency diagnostics only)
  int16_t raw[SAMPLES_PER_PKT][N_PER_NODE][6];   // ax ay az gx gy gz in MPU6050 register units, chip axes
};
#pragma pack(pop)
static_assert(sizeof(NodePkt) == 60, "NodePkt must be 60 B");
constexpr uint16_t NODE_MIN_MTU = sizeof(NodePkt) + 3;   // 63

inline bool validBit(uint8_t valid, uint8_t k, uint8_t s) { return (valid >> (k * N_PER_NODE + s)) & 1u; }
inline void setValid(uint8_t& valid, uint8_t k, uint8_t s) { valid |= (uint8_t)(1u << (k * N_PER_NODE + s)); }

// Parse a notification. False = wrong size / type / version / node id.
inline bool parse(const uint8_t* d, size_t n, NodePkt& out) {
  if (n != sizeof(NodePkt) || d[0] != PKT_NODE || d[1] != VERSION || d[2] >= N_NODES) return false;
  memcpy(&out, d, sizeof(out));
  return true;
}

// Sample-index continuity of one node (handles uint16 wrap of seq): returns the number of samples
// missing before this packet (0 = continuous; the first packet after reset() also returns 0).
class SeqTracker {
 public:
  uint32_t lost = 0, packets = 0;
  uint16_t gap(uint16_t seq) {
    uint16_t g = 0;
    if (_have) {
      uint16_t d = (uint16_t)(seq - _last);
      if (d == 0 || d > 0x8000) { _have = true; _last = seq; packets++; return 0; }   // duplicate / restart
      g = (uint16_t)((d - 1) * SAMPLES_PER_PKT);
      lost += g;
    }
    _have = true;
    _last = seq;
    packets++;
    return g;
  }
  void reset() { _have = false; }

 private:
  bool _have = false;
  uint16_t _last = 0;
};

// Node clock -> hub clock. A packet leaves the node right after its last sample, so
//   arrival_hub = t_us_node + (SAMPLES_PER_PKT - 1) * period + latency + offset.
// The offset is tracked from the FASTEST packets (minimum of arrival - t_us), with a slow upward leak so the
// estimate follows crystal drift (+-40 ppm = 40 us/s) in both directions. Jitter of slower packets does not
// move it; what remains is the unknown part of the minimum latency (a few ms, constant).
class ClockMap {
 public:
  uint32_t leakUs = 2;   // per packet: 100 us/s at 50 packets/s
  bool have = false;
  uint32_t offset = 0;   // hub_us - node_us
  void update(uint32_t nodeT0, uint32_t arrivalHubUs) {
    uint32_t cand = arrivalHubUs - nodeT0 - (SAMPLES_PER_PKT - 1) * SAMPLE_PERIOD_US - MIN_LATENCY_US;
    if (!have || (int32_t)(cand - offset) < 0) { offset = cand; have = true; }
    else offset += leakUs;
  }
  uint32_t toHub(uint32_t nodeUs) const { return nodeUs + offset; }
  void reset() { have = false; }
};

}  // namespace nproto
