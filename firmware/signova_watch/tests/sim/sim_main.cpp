// Whole-firmware simulation on the PC: the unmodified sketch (setup/loop, sensor task, BLE, OLED,
// DFPlayer, buttons) runs against simulated hardware and a scripted "phone".
//   - TCA9548A + 6 MPU6050 with a register model (reset, sleep, full-scale config, 14-byte burst read)
//   - hand motion truth (palm rotation, finger bends, linear acceleration), injected gyro bias + noise
//   - sensor unplug / replug, buttons, DFPlayer BUSY pin, OLED I2C traffic on the shared bus
// Build + run: tests/sim/run_sim.sh  (right and left watch)
#include "../../signova_watch.ino"
#include "../../dfplayer_frame.h"
#include "../../node_proto.h"
#include <NimBLEDevice.h>
#include <U8g2lib.h>
#include <atomic>
#include <chrono>
#include <deque>
#include <functional>
#include <map>
#include <random>
#include <thread>
#include <vector>
#include <fcntl.h>
#include <unistd.h>

using namespace sq;
using Clock = std::chrono::steady_clock;
static Clock::time_point T0 = Clock::now();
static int g_ptyFd = -1;   // SIM_PTY: USB serial bridged to a pseudo-terminal (tools/watch_serial.py)

// ======================================================================= mock plumbing
SimUsbSerial Serial;
SimUart Serial1;
TwoWire Wire;

void delay(unsigned long ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }
void delayMicroseconds(unsigned int us) { std::this_thread::sleep_for(std::chrono::microseconds(us)); }

struct SimSemaphore { std::timed_mutex m; };
struct SimQueue { std::mutex m; std::deque<std::vector<uint8_t>> d; size_t len, size; };

SemaphoreHandle_t xSemaphoreCreateMutex() { return new SimSemaphore(); }
BaseType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t t) {
  return (t == 0 ? s->m.try_lock() : s->m.try_lock_for(std::chrono::milliseconds(t))) ? pdTRUE : pdFALSE;
}
BaseType_t xSemaphoreGive(SemaphoreHandle_t s) { s->m.unlock(); return pdTRUE; }
QueueHandle_t xQueueCreate(uint32_t len, uint32_t size) { auto q = new SimQueue(); q->len = len; q->size = size; return q; }
BaseType_t xQueueSend(QueueHandle_t q, const void* item, TickType_t) {
  std::lock_guard<std::mutex> g(q->m);
  if (q->d.size() >= q->len) return pdFALSE;
  const uint8_t* p = (const uint8_t*)item;
  q->d.emplace_back(p, p + q->size);
  return pdTRUE;
}
BaseType_t xQueueReceive(QueueHandle_t q, void* item, TickType_t) {
  std::lock_guard<std::mutex> g(q->m);
  if (q->d.empty()) return pdFALSE;
  memcpy(item, q->d.front().data(), q->size);
  q->d.pop_front();
  return pdTRUE;
}
BaseType_t xTaskCreatePinnedToCore(void (*fn)(void*), const char*, uint32_t, void* arg, uint32_t, TaskHandle_t*, int) {
  std::thread(fn, arg).detach();
  return pdTRUE;
}
BaseType_t xTaskCreate(void (*fn)(void*), const char*, uint32_t, void* arg, uint32_t, TaskHandle_t*) {
  std::thread(fn, arg).detach();
  return pdTRUE;
}
void vTaskDelay(TickType_t t) { std::this_thread::sleep_for(std::chrono::milliseconds(t)); }
TickType_t xTaskGetTickCount() { return (TickType_t)(simhw::nowUs() / 1000); }
void vTaskDelayUntil(TickType_t* last, TickType_t period) {
  *last += period;
  std::this_thread::sleep_until(T0 + std::chrono::milliseconds(*last));
}

// ---- NimBLE stand-in
static NimBLEServer g_server;
static NimBLEAdvertising g_adv;
static std::map<std::string, NimBLECharacteristic*> g_chars;
NimBLEServer* NimBLEDevice::createServer() { return &g_server; }
NimBLEAdvertising* NimBLEDevice::getAdvertising() { return &g_adv; }
static NimBLEScan g_scan;
static std::mutex g_clientsM;
static std::vector<NimBLEClient*> g_clients;
NimBLEScan* NimBLEDevice::getScan() { return &g_scan; }
NimBLEClient* NimBLEDevice::createClient() {
  std::lock_guard<std::mutex> g(g_clientsM);
  g_clients.push_back(new NimBLEClient());
  return g_clients.back();
}
NimBLECharacteristic* NimBLEService::createCharacteristic(const char* uuid, uint32_t props) {
  auto c = new NimBLECharacteristic();
  c->uuid = uuid;
  c->props = props;
  g_chars[uuid] = c;
  return c;
}
namespace simble {
NimBLEServer* server() { return &g_server; }
NimBLECharacteristic* characteristic(const std::string& u) { return g_chars.at(u); }
}  // namespace simble

struct Notif { double t; std::vector<uint8_t> d; };
static std::mutex g_notifM;
static std::vector<Notif> g_frames, g_events, g_nodeData;
static uint16_t g_linkMtu = 23;
static int g_truncated = 0;
bool NimBLECharacteristic::notify(const uint8_t* d, size_t n, uint16_t) const {
  std::lock_guard<std::mutex> g(g_notifM);
  if (n + 3 > g_linkMtu) g_truncated++;   // a real stack would cut the value to MTU-3
  Notif x{simhw::nowUs() / 1e6, std::vector<uint8_t>(d, d + n)};
  if (uuid == SIGNOVA_FRAME_UUID) g_frames.push_back(x);
  else if (uuid == SIGNOVA_NODE_DATA_UUID) g_nodeData.push_back(x);
  else g_events.push_back(x);
  return true;
}

// ---- OLED hooks
static std::mutex g_oledM;
static std::map<std::string, double> g_oledStrings;   // string -> first time drawn
static std::atomic<int> g_oledRows{0};
namespace simoled {
void frameDrawn(const std::vector<std::string>& s) {
  std::lock_guard<std::mutex> g(g_oledM);
  double t = simhw::nowUs() / 1e6;
  for (auto& x : s) if (!g_oledStrings.count(x)) g_oledStrings[x] = t;
}
void rowsSent(int n) { g_oledRows += n; }
}  // namespace simoled

void SimUsbSerial::emit(const char* s) {
  std::lock_guard<std::mutex> g(_m);
  for (; *s; s++) {
    if (*s == '\n') { simhw::serialOut(_line); _line.clear(); }
    else _line += *s;
  }
}

// ======================================================================= hand truth
static const float DEG = (float)M_PI / 180.0f;
static float env(float t, float a, float b, int m) {   // smooth bump, zero (with zero slope) at a and b
  if (t <= a || t >= b) return 0;
  float s = sinf((float)M_PI * m * (t - a) / (b - a));
  return s * s;
}
static const float MOVE_A = 3.0f, MOVE_B = 8.0f;
static Quat truthPalm(float t) {
  float e = env(t, MOVE_A, MOVE_B, 1), u = t - MOVE_A;
  return mul(mul(fromAxisAngle(v3(0, 0, 1), 0.9f * e * sinf(0.9f * u)),
                 fromAxisAngle(v3(0, 1, 0), 0.7f * e * sinf(1.6f * u))),
             fromAxisAngle(v3(1, 0, 0), 0.5f * e * sinf(2.3f * u + 0.5f)));
}
static const float BEND_AMP[6] = {0, 40, 90, 70, 60, 50};
static const int BEND_M[6] = {1, 3, 2, 1, 2, 1};
static float bend(int i, float t) { return i == 0 ? 0 : BEND_AMP[i] * DEG * env(t, MOVE_A, MOVE_B, BEND_M[i]); }
static Quat truthRel(int i, float t) { return fromAxisAngle(v3(0, 1, 0), bend(i, t)); }   // hinge = Y
static Quat truthQ(int i, float t) { return i == 0 ? truthPalm(t) : mul(truthPalm(t), truthRel(i, t)); }
static Vec3 linAcc(float t) {
  if (getenv("SIM_NO_LIN")) return v3(0, 0, 0);
  float e = env(t, MOVE_A, MOVE_B, 1), u = t - MOVE_A;
  return scale(v3(sinf(2.1f * u), cosf(1.7f * u), 0.5f * sinf(3.3f * u)), 2.5f * e);
}
static Vec3 truthGyro(int i, float t) {   // body rate via central difference
  const float h = 0.0005f;
  Quat d = mul(conj(truthQ(i, t - h)), truthQ(i, t + h));
  if (d.w < 0) d = Quat{-d.w, -d.x, -d.y, -d.z};
  float s = sqrtf(d.x * d.x + d.y * d.y + d.z * d.z);
  if (s < 1e-12f) return v3(0, 0, 0);
  return scale(v3(d.x, d.y, d.z), 2.0f * atan2f(s, d.w) / (s * 2 * h));
}
static Vec3 truthAcc(int i, float t) { return rotate(conj(truthQ(i, t)), add(v3(0, 0, GRAVITY), linAcc(t))); }
// Accelerometer error of the PALM chip (like the real watch): raw = a_true / scale + offset.
// The firmware gets the exact inverse via "K <ch> ox oy oz sx sy sz" at t = 0.4 s.
static const float ACC_ERR_OFF[3] = {0.4f, -0.3f, 0.2f}, ACC_ERR_SCALE[3] = {1.05f, 0.97f, 1.02f};
static Vec3 injectedBias(int i) { return v3(0.02f + 0.004f * i, -0.015f, 0.01f - 0.003f * i); }   // rad/s, ~1 deg/s

// ======================================================================= simulated hardware
struct SimMpu {
  uint8_t regs[128] = {};
  uint8_t ptr = 0;
  bool present = true;
  int idx = 0;
  std::mt19937 rng{1234};
  void reset() { memset(regs, 0, sizeof(regs)); regs[0x6B] = 0x40; regs[0x75] = 0x68; }
  bool asleep() const { return regs[0x6B] & 0x40; }
  void write(const uint8_t* d, size_t n) {
    ptr = d[0];
    for (size_t k = 1; k < n; k++) {
      uint8_t r = ptr++ & 0x7F;
      if (r == 0x6B && (d[k] & 0x80)) { reset(); continue; }
      regs[r] = d[k];
    }
  }
  void sample() {
    float t = simhw::nowUs() / 1e6f;
    std::normal_distribution<float> gn(0, 0.0015f), an(0, 0.03f);
    Vec3 g = add(truthGyro(idx, t), injectedBias(idx)), a = truthAcc(idx, t);
    // chip mounted as AXIS_MAP says: contract[k] = sign_k * chip[|c_k| - 1]  ->  chip = inverse
    auto toChip = [&](Vec3 c) {
      const float cv[3] = {c.x, c.y, c.z};
      float ch[3] = {0, 0, 0};
      for (int k = 0; k < 3; k++) { int8_t code = AXIS_MAP[idx].c[k]; ch[abs(code) - 1] = code > 0 ? cv[k] : -cv[k]; }
      return v3(ch[0], ch[1], ch[2]);
    };
    g = toChip(g);
    a = toChip(a);
    if (idx == 0)
      a = v3(a.x / ACC_ERR_SCALE[0] + ACC_ERR_OFF[0], a.y / ACC_ERR_SCALE[1] + ACC_ERR_OFF[1],
             a.z / ACC_ERR_SCALE[2] + ACC_ERR_OFF[2]);
    int afs = (regs[0x1C] >> 3) & 3, gfs = (regs[0x1B] >> 3) & 3;
    float alsb = 16384.0f / (1 << afs), glsb = 131.0f / (1 << gfs) / DEG;   // per (m/s^2 / g), per rad/s
    auto q16 = [](float v) { long x = lrintf(v); return (int16_t)(x > 32767 ? 32767 : x < -32768 ? -32768 : x); };
    int16_t v[7] = {q16((a.x + an(rng)) / GRAVITY * alsb), q16((a.y + an(rng)) / GRAVITY * alsb),
                    q16((a.z + an(rng)) / GRAVITY * alsb), 0,
                    q16((g.x + gn(rng)) * glsb), q16((g.y + gn(rng)) * glsb), q16((g.z + gn(rng)) * glsb)};
    for (int k = 0; k < 7; k++) { regs[0x3B + 2 * k] = (uint8_t)(v[k] >> 8); regs[0x3C + 2 * k] = (uint8_t)v[k]; }
  }
  void read(uint8_t* d, size_t n) {
    if (ptr == 0x3B && !asleep()) sample();
    for (size_t k = 0; k < n; k++) d[k] = regs[(ptr + k) & 0x7F];
    ptr += n;
  }
};

static SimMpu g_mpu[8];            // index = TCA channel
static std::mutex g_hwM;
static uint8_t g_tcaMask = 0;
static std::atomic<std::thread::id> g_i2cOwner{};
static std::atomic<int> g_i2cViolations{0};
static std::atomic<int> g_i2cTransactions{0};

namespace simhw {
uint64_t nowUs() { return (uint64_t)std::chrono::duration_cast<std::chrono::microseconds>(Clock::now() - T0).count(); }

void i2cBegin() {
  std::thread::id none{}, me = std::this_thread::get_id();
  std::thread::id cur = g_i2cOwner.load();
  if (cur != none && cur != me) g_i2cViolations++;   // two threads inside the bus at once
  g_i2cOwner = me;
  g_i2cTransactions++;
}
void i2cEnd() { g_i2cOwner = std::thread::id{}; }

static SimMpu* selected(uint8_t addr) {
#if HAS_TCA
  if (addr != MPU_ADDR) return nullptr;
  SimMpu* found = nullptr;
  for (int c = 0; c < 8; c++)
    if ((g_tcaMask >> c) & 1 && g_mpu[c].present) found = &g_mpu[c];
  return found;
#else   // left 3 ESP: this ESP's two sensors at 0x68 (g_mpu[0]) and 0x69 (g_mpu[1])
  if (addr != MPU_ADDR && addr != MPU_ADDR + 1) return nullptr;
  SimMpu* m = &g_mpu[addr - MPU_ADDR];
  return m->present ? m : nullptr;
#endif
}
int i2cWrite(uint8_t addr, const uint8_t* d, size_t n) {
  std::lock_guard<std::mutex> g(g_hwM);
  if (addr == TCA_ADDR) { if (n) g_tcaMask = d[0]; return 0; }
  if (addr == OLED_ADDR) return HAS_OLED ? 0 : 2;
  if (addr == MPU_ADDR || addr == MPU_ADDR + 1) {
    SimMpu* m = selected(addr);
    if (!m) return 2;
    if (n) m->write(d, n);
    return 0;
  }
  return 2;
}
size_t i2cRead(uint8_t addr, uint8_t* d, size_t n) {
  std::lock_guard<std::mutex> g(g_hwM);
  SimMpu* m = selected(addr);
  if (!m) return 0;
  m->read(d, n);
  return n;
}

// ---- pins: buttons (LOW = pressed), DFPlayer BUSY
struct Press { double a, b; };
static std::vector<Press> g_press[2];
static double g_busyLowFrom = -1, g_busyLowTo = -1;
int pinRead(int pin) {
  double t = nowUs() / 1e6;
  (void)t;
#if HAS_BUTTONS
  for (int k = 0; k < 2; k++)
    if (pin == (k ? PIN_BTN2 : PIN_BTN1)) {
      for (auto& p : g_press[k]) if (t >= p.a && t < p.b) return LOW;
      return HIGH;
    }
#endif
#if HAS_DFPLAYER
#ifdef SIM_DFP_NO_BUSY
  if (pin == PIN_DFP_BUSY) return HIGH;   // BUSY not wired (as on the real right watch)
#else
  if (pin == PIN_DFP_BUSY) { std::lock_guard<std::mutex> g(g_hwM); return (t >= g_busyLowFrom && t < g_busyLowTo) ? LOW : HIGH; }
#endif
#endif
  return HIGH;
}
void pinWrite(int, int) {}

// ---- DFPlayer on Serial1
static dfp::Parser g_dfpParser;
static std::vector<std::pair<uint8_t, uint16_t>> g_dfpCmds;
static std::deque<uint8_t> g_dfpOut;
static std::vector<double> g_dfpPending;   // times when tracks end (module sends 0x3D)
void uartWrite(const uint8_t* d, size_t n) {
  std::lock_guard<std::mutex> g(g_hwM);
  double t = nowUs() / 1e6;
  for (size_t k = 0; k < n; k++) {
    if (!g_dfpParser.feed(d[k])) continue;
    g_dfpCmds.push_back({g_dfpParser.cmd, g_dfpParser.param});
    if (g_dfpParser.cmd == dfp::CMD_PLAY_MP3 && g_dfpParser.param == 99) {   // not on the card: error 6
      uint8_t r[10];
      dfp::build(r, dfp::EV_ERROR, 6);
      for (uint8_t b : r) g_dfpOut.push_back(b);
    } else if (g_dfpParser.cmd == dfp::CMD_PLAY_MP3) {
      g_busyLowFrom = t + 0.08; g_busyLowTo = t + 0.5;
#ifdef SIM_DFP_NO_BUSY
      g_dfpPending.clear();                                     // a new PLAY ends the current track silently
      g_dfpPending.push_back(t + 0.5);                          // "finished" ...
      g_dfpPending.push_back(t + 0.505);                        // ... and its usual repeat
#endif
    }
    if (g_dfpParser.cmd == dfp::CMD_STOP) { g_busyLowTo = t; g_dfpPending.clear(); }
    if (g_dfpParser.cmd == dfp::CMD_QUERY_TF_FILES) {   // card with 12 files
      uint8_t r[10];
      dfp::build(r, dfp::CMD_QUERY_TF_FILES, 12);
      for (uint8_t b : r) g_dfpOut.push_back(b);
    }
  }
}
int uartAvailable() {
  std::lock_guard<std::mutex> g(g_hwM);
  double t = nowUs() / 1e6;
  while (!g_dfpPending.empty() && g_dfpPending.front() <= t) {
    uint8_t r[10];
    dfp::build(r, dfp::EV_TF_FINISHED, 1);
    for (uint8_t b : r) g_dfpOut.push_back(b);
    g_dfpPending.erase(g_dfpPending.begin());
  }
  return (int)g_dfpOut.size();
}
int uartRead() {
  std::lock_guard<std::mutex> g(g_hwM);
  if (g_dfpOut.empty()) return -1;
  int b = g_dfpOut.front();
  g_dfpOut.pop_front();
  return b;
}

// ---- USB serial
static std::mutex g_serM;
static std::deque<char> g_serIn;
static std::vector<std::pair<double, std::string>> g_serOut;
void serialOut(const std::string& line) {
  std::lock_guard<std::mutex> g(g_serM);
  g_serOut.push_back({nowUs() / 1e6, line});
  if (g_ptyFd >= 0) { std::string l = line + "\n"; (void)!write(g_ptyFd, l.data(), l.size()); }
  if (!line.empty() && line[0] != '-' && !(line[0] >= '0' && line[0] <= '9')) printf("    | %s\n", line.c_str());
}
int serialInAvailable() {
  std::lock_guard<std::mutex> g(g_serM);
  if (g_ptyFd >= 0) {
    char b[64];
    ssize_t n = read(g_ptyFd, b, sizeof(b));
    for (ssize_t k = 0; k < n; k++) g_serIn.push_back(b[k]);
  }
  return (int)g_serIn.size();
}
int serialInRead() {
  std::lock_guard<std::mutex> g(g_serM);
  if (g_serIn.empty()) return -1;
  char c = g_serIn.front();
  g_serIn.pop_front();
  return c;
}
}  // namespace simhw

// ======================================================================= the phone
static NimBLEConnInfo g_conn;
static uint8_t g_cmdSeq = 0;
static void phoneConnect(uint16_t mtu) {
  { std::lock_guard<std::mutex> g(g_notifM); g_linkMtu = mtu; }
  g_conn.mtu = mtu;
  g_server.cb->onConnect(&g_server, g_conn);
}
static void phoneDisconnect() { g_server.cb->onDisconnect(&g_server, g_conn, 0x13); }
static void phoneSubscribe(const char* uuid) {
  auto c = simble::characteristic(uuid);
  c->cb->onSubscribe(c, g_conn, 1);
}
static uint8_t phoneCmd(uint8_t cmd, std::vector<uint8_t> payload = {}) {
  auto c = simble::characteristic(SIGNOVA_CMD_UUID);
  c->value.v = {cmd, ++g_cmdSeq};
  c->value.v.insert(c->value.v.end(), payload.begin(), payload.end());
  c->cb->onWrite(c, g_conn);
  return g_cmdSeq;
}
static int ackStatus(uint8_t cmd, uint8_t seq) {   // -1 = no ACK
  std::lock_guard<std::mutex> g(g_notifM);
  for (auto& e : g_events)
    if (e.d.size() >= 4 && e.d[0] == proto::EV_ACK && e.d[1] == seq && e.d[2] == cmd) return e.d[3];
  return -1;
}
static std::vector<Notif> eventsOf(uint8_t type) {
  std::lock_guard<std::mutex> g(g_notifM);
  std::vector<Notif> r;
  for (auto& e : g_events) if (e.d[0] == type) r.push_back(e);
  return r;
}
static void typeSerial(char ch) { std::lock_guard<std::mutex> g(simhw::g_serM); simhw::g_serIn.push_back(ch); }


// ======================================================================= the nodes (left 3 ESP: hub test)
// Node A / node B as seen over BLE: raw 100 Hz samples from the simulated MPU6050 of channels 2..5, two per
// notification, with BLE latency jitter (5-25 ms, 2 % hiccups of +80 ms, order kept) and 1 % lost packets.
// Node B goes off-air from NODE_B_OFF to NODE_B_ON (disconnect, then advertises again).
#if IS_3ESP && !IS_NODE
static const double NODE_B_OFF = 4.0, NODE_B_ON = 4.6;
struct SimNode {
  std::atomic<bool> online{true};
  NimBLEClient* client = nullptr;
  NimBLEAdvertisedDevice adv;
  uint16_t seq = 0;
  std::deque<std::pair<double, nproto::NodePkt>> pending;
  double lastDeliver = 0;
  int sent = 0, dropped = 0, hiccups = 0, connects = 0;
};
static SimNode g_node[2];
static std::mutex g_nodeM;
namespace simble {
bool clientConnect(NimBLEClient* c, const NimBLEAddress& a) {
  std::lock_guard<std::mutex> g(g_nodeM);
  for (int k = 0; k < 2; k++)
    if (g_node[k].adv.addr == a && g_node[k].online) { g_node[k].client = c; g_node[k].connects++; return true; }
  return false;
}
}  // namespace simble
static void readNodeSensor(int ch, int16_t raw[6]) {
  std::lock_guard<std::mutex> g(g_hwM);
  SimMpu& m = g_mpu[ch];
  m.regs[0x1C] = MPU_ACCEL_FS << 3; m.regs[0x1B] = MPU_GYRO_FS << 3; m.regs[0x6B] = 0x01;   // configured by the node
  uint8_t b[14];
  m.ptr = 0x3B;
  m.read(b, 14);
  int16_t v[7];
  for (int k = 0; k < 7; k++) v[k] = (int16_t)((b[2 * k] << 8) | b[2 * k + 1]);
  raw[0] = v[0]; raw[1] = v[1]; raw[2] = v[2]; raw[3] = v[4]; raw[4] = v[5]; raw[5] = v[6];
}
static void nodeThread() {
  std::mt19937 rng(77);
  std::uniform_real_distribution<double> u(0, 1);
  for (int k = 0; k < 2; k++) {
    g_node[k].adv.name = NODE_NAME[k];
    g_node[k].adv.svc = SIGNOVA_NODE_SVC_UUID;
    g_node[k].adv.addr = NimBLEAddress(k ? "aa:bb:cc:00:00:0b" : "aa:bb:cc:00:00:0a");
  }
  nproto::NodePkt pkt[2]{};
  int j = 0;
  double lastAdv = 0;
  auto next = Clock::now();
  for (;;) {
    next += std::chrono::milliseconds(10);
    std::this_thread::sleep_until(next);
    double t = simhw::nowUs() / 1e6;
    bool bOn = !(t >= NODE_B_OFF && t < NODE_B_ON);
    if (g_node[1].online != bOn) {
      g_node[1].online = bOn;
      if (!bOn) {
        NimBLEClient* c;
        { std::lock_guard<std::mutex> g(g_nodeM); c = g_node[1].client; g_node[1].client = nullptr; g_node[1].pending.clear(); }
        if (c && c->conn) { c->conn = false; c->cb->onDisconnect(c, 0x08); }
      }
    }
    for (int k = 0; k < 2; k++) {
      if (j == 0) { memset(&pkt[k], 0, sizeof(pkt[k])); pkt[k].t_us = micros(); }
      for (int s2 = 0; s2 < 2; s2++) {
        readNodeSensor(2 + 2 * k + s2, pkt[k].raw[j][s2]);
        nproto::setValid(pkt[k].valid, (uint8_t)j, (uint8_t)s2);
      }
    }
    if (++j == 2) {
      j = 0;
      std::lock_guard<std::mutex> g(g_nodeM);
      for (int k = 0; k < 2; k++) {
        SimNode& n = g_node[k];
        pkt[k].type = nproto::PKT_NODE; pkt[k].version = nproto::VERSION; pkt[k].node_id = (uint8_t)k;
        pkt[k].seq = n.seq++;
        if (!n.online || !n.client || !n.client->conn) continue;
        if (u(rng) < 0.01) { n.dropped++; continue; }
        double lat = 0.005 + 0.02 * u(rng);
        if (u(rng) < 0.02) { lat += 0.08; n.hiccups++; }
        n.lastDeliver = std::max(n.lastDeliver, t + lat);
        n.pending.push_back({n.lastDeliver, pkt[k]});
      }
    }
    for (int k = 0; k < 2; k++) {
      for (;;) {
        NimBLEClient* c;
        nproto::NodePkt p;
        {
          std::lock_guard<std::mutex> g(g_nodeM);
          SimNode& n = g_node[k];
          if (n.pending.empty() || n.pending.front().first > t || !n.client) break;
          p = n.pending.front().second;
          n.pending.pop_front();
          c = n.client;
          n.sent++;
        }
        NimBLERemoteCharacteristic::notify_callback cb;
        { std::lock_guard<std::mutex> g(c->svc.chr.m); cb = c->svc.chr.cb; }
        if (cb) cb(&c->svc.chr, reinterpret_cast<uint8_t*>(&p), sizeof(p), true);
      }
    }
    if (g_scan.scanning && g_scan.cb && t - lastAdv > 0.1) {   // advertisements of nodes not connected
      lastAdv = t;
      for (int k = 0; k < 2; k++) {
        bool conn;
        { std::lock_guard<std::mutex> g(g_nodeM); conn = g_node[k].client && g_node[k].client->conn; }
        if (g_node[k].online && !conn) g_scan.cb->onResult(&g_node[k].adv);
      }
    }
  }
}
#else
namespace simble { bool clientConnect(NimBLEClient*, const NimBLEAddress&) { return false; } }
#endif

// ======================================================================= checks
static int hubMain();
static int g_pass = 0, g_fail = 0;
static void check(bool ok, const char* what, const char* detailFmt = "", ...) {
  char d[256] = "";
  va_list ap;
  va_start(ap, detailFmt);
  vsnprintf(d, sizeof(d), detailFmt, ap);
  va_end(ap);
  printf("  [%s] %s%s%s\n", ok ? "OK  " : "GAGAL", what, d[0] ? "  -- " : "", d);
  (ok ? g_pass : g_fail)++;
}
static proto::FramePkt asFrame(const Notif& n) { proto::FramePkt p; memcpy(&p, n.d.data(), sizeof(p)); return p; }
static Quat fq(const proto::FramePkt& p, int i) {
  return normalize(Quat{p.q[i][0] / 16384.0f, p.q[i][1] / 16384.0f, p.q[i][2] / 16384.0f, p.q[i][3] / 16384.0f});
}


#if IS_NODE
// ======================================================================= node firmware test
// The unmodified node firmware (node_main.cpp) with two simulated MPU6050 at 0x68 / 0x69 and a scripted hub
// that connects, subscribes, sees sensor 0x69 unplugged 1.5-2.0 s, then disconnects at 2.6 s.
static int nodeMain() {
  printf("== Simulasi firmware NODE %s jam kiri 3 ESP (%s)\n   log firmware (baris diawali |):\n", SIGNOVA_NODE_ID ? "B" : "A",
         NODE_NAME[SIGNOVA_NODE_ID]);
  for (int k = 0; k < 2; k++) { g_mpu[k].idx = 2 + k; g_mpu[k].rng.seed(300 + k); g_mpu[k].reset(); g_mpu[k].present = true; }
  for (int c = 2; c < 8; c++) g_mpu[c].present = false;
  setup();
  struct Step { double t; std::function<void()> f; bool done; };
  std::vector<Step> steps = {
    {0.3, [&] { phoneConnect(247); phoneSubscribe(SIGNOVA_NODE_DATA_UUID); }, false},
    {1.5, [&] { std::lock_guard<std::mutex> g(g_hwM); g_mpu[1].present = false; }, false},
    {2.0, [&] { std::lock_guard<std::mutex> g(g_hwM); g_mpu[1].present = true; g_mpu[1].reset(); }, false},
    {2.6, [&] { phoneDisconnect(); }, false},
  };
  while (simhw::nowUs() / 1e6 < 3.0) {
    double t = simhw::nowUs() / 1e6;
    for (auto& st : steps) if (!st.done && t >= st.t) { st.done = true; st.f(); }
    loop();
  }
  printf("\n== Pemeriksaan\n");
  std::vector<Notif> d;
  { std::lock_guard<std::mutex> g(g_notifM); d = g_nodeData; }
  bool bootOk = false, boot69 = false;
  for (auto& l : simhw::g_serOut) {
    if (l.second.find("sensor 0x68: OK") != std::string::npos) bootOk = true;
    if (l.second.find("sensor 0x69: OK") != std::string::npos) boot69 = true;
  }
  check(bootOk && boot69, "boot: sensor 0x68 dan 0x69 terdeteksi");
  check(g_adv.started && g_adv.name == NODE_NAME[SIGNOVA_NODE_ID], "iklan BLE dengan nama node", "\"%s\"", g_adv.name.c_str());
  std::vector<nproto::NodePkt> ps;
  std::vector<double> pt;
  int badParse = 0;
  for (auto& n : d) {
    nproto::NodePkt p;
    if (!nproto::parse(n.d.data(), n.d.size(), p) || p.node_id != SIGNOVA_NODE_ID) { badParse++; continue; }
    ps.push_back(p); pt.push_back(n.t);
  }
  int gaps = 0, badDt = 0;
  for (size_t k = 1; k < ps.size(); k++) {
    if ((uint16_t)(ps[k].seq - ps[k - 1].seq) != 1) gaps++;
    long dtUs = (long)(ps[k].t_us - ps[k - 1].t_us);
    if (labs(dtUs - 20000) > 3000) badDt++;
  }
  double span = pt.size() > 1 ? pt.back() - pt.front() : 0;
  double rate = span > 0 ? (pt.size() - 1) / span : 0;
  check(badParse == 0 && fabs(rate - 50) < 1.5 && gaps == 0 && badDt == 0, "paket 60 B, 50/s, seq & waktu sampel kontinu",
        "%zu paket, %.1f/s, %d rusak, %d celah seq, %d selang waktu salah", ps.size(), rate, badParse, gaps, badDt);
  bool afterDisc = false;
  for (double t : pt) if (t > 2.65) afterDisc = true;
  check(!ps.empty() && pt.front() < 0.4 && !afterDisc, "kirim hanya saat ESP utama tersambung & berlangganan",
        "paket pertama %.2f s, setelah putus: %s", pt.empty() ? -1.0 : pt.front(), afterDisc ? "ADA" : "tidak ada");
  int full = 0, notFull = 0, s1Gone = 0, s0Kept = 0, resetSeen = 0, inFault = 0;
  for (size_t k = 0; k < ps.size(); k++) {
    double t = pt[k];
    bool fault = t > 1.45 && t < 2.0 + SENSOR_RETRY_MS / 1000.0 + 0.1;
    if (!fault) (ps[k].valid == 0x0F ? full : notFull)++;
    if (t > 1.6 && t < 1.95) {
      inFault++;
      if (!(ps[k].valid & 0x0A)) s1Gone++;
      if ((ps[k].valid & 0x05) == 0x05) s0Kept++;
    }
    if (t > 2.0 && t < 2.5 && (ps[k].reset & 0x02)) resetSeen++;
  }
  check(notFull == 0 && full > 60, "semua sampel valid di luar uji cabut", "%d lengkap, %d tidak", full, notFull);
  check(inFault > 10 && s1Gone == inFault && s0Kept == inFault && resetSeen == 1,
        "0x69 dicabut: bit valid hilang (0x68 tetap), dipasang lagi: bit reset sekali", "%d/%d paket, reset %d x",
        s1Gone, inFault, resetSeen);
  // raw values = simulated chip (hand still before 3 s): |a| = 1 g, gyro = injected bias
  double aN = 0, gErr = 0;
  int n = 0;
  for (size_t k = 0; k < ps.size(); k++) {
    if (pt[k] < 0.5 || pt[k] > 1.4) continue;
    for (int j = 0; j < 2; j++) {
      const int16_t* r = ps[k].raw[j][0];
      Vec3 a = scale(v3(r[0], r[1], r[2]), GRAVITY / ACC_LSB_PER_G);
      Vec3 g = scale(v3(r[3], r[4], r[5]), DEG / GYRO_LSB_PER_DPS);
      aN += norm(a); gErr = fmax(gErr, norm(sub(g, injectedBias(2)))); n++;
    }
  }
  aN /= n ? n : 1;
  check(n > 50 && fabs(aN - GRAVITY) < 0.15 && gErr < 0.02, "data mentah = chip (skala +-8 g / +-2000 deg/s)",
        "|a| rata-rata %.3f m/s^2, galat gyro maks %.4f rad/s", aN, gErr);
  check(g_truncated == 0, "tidak ada notifikasi melebihi MTU", "%d", g_truncated);
  printf("\n== %d OK, %d GAGAL\n", g_pass, g_fail);
  fflush(stdout);
  std::_Exit(g_fail ? 1 : 0);
}
#endif

int main() {
#if IS_NODE
  return nodeMain();
#else
  return hubMain();
#endif
}

#if !IS_NODE
static int hubMain() {
  printf("== Simulasi firmware jam %s (fusi %s), sensor %sch", IS_RIGHT ? "KANAN" : (IS_3ESP ? "KIRI 3 ESP (ESP utama)" : "KIRI"),
         FUSION_MODE == FUSION_MODE_DMP ? "DMP" : "Mahony", HAS_TCA ? "TCA " : "");
  for (int i = 0; i < 6; i++) {
    SimMpu& m = g_mpu[SENSOR_TCA_CH[i]];
    m.idx = i; m.rng.seed(100 + i); m.reset();
    printf(" %u", SENSOR_TCA_CH[i]);
  }
  for (int c = 0; c < 8; c++) {   // channels without a sensor
    bool used = false;
    for (int i = 0; i < 6; i++) used |= SENSOR_TCA_CH[i] == c;
    g_mpu[c].present = used;
  }
  printf("\n   log firmware (baris diawali |):\n");

  if (const char* ptyFile = getenv("SIM_PTY")) {
    g_ptyFd = posix_openpt(O_RDWR | O_NOCTTY);
    grantpt(g_ptyFd);
    unlockpt(g_ptyFd);
    FILE* f = fopen(ptyFile, "w");
    fprintf(f, "%s\n", ptsname(g_ptyFd));
    fclose(f);
    printf("   SIM_PTY: port serial virtual %s, menunggu alat...\n", ptsname(g_ptyFd));
    fflush(stdout);
    // wait for the first byte from the tool, then start the clock (boot happens "when plugged in")
    char b;
    for (int i = 0; i < 6000; i++) {
      ssize_t n = read(g_ptyFd, &b, 1);
      if (n == 1) { simhw::g_serIn.push_back(b); break; }
      usleep(5000);
    }
    fcntl(g_ptyFd, F_SETFL, O_NONBLOCK);
    T0 = Clock::now();
  }

#if IS_3ESP && !IS_NODE
  std::thread(nodeThread).detach();
#endif
  setup();

  const double END = IS_RIGHT ? 10.6 : (IS_3ESP ? 7.5 : 6.0);
  const int RING_CH = SENSOR_TCA_CH[4];
  uint8_t sHello = 0, sStart = 0, sTxt = 0, sPlay = 0, sVol = 0, sBad = 0, sTime = 0, sStart23 = 0, sCalMove = 0, sCalStill = 0;
  struct Step { double t; std::function<void()> f; bool done; };
  auto typeLine = [](const std::string& l) { for (char c : l) typeSerial(c); typeSerial('\n'); };
  std::vector<Step> steps = {
    {0.4, [&] { char b[96];
                snprintf(b, sizeof(b), "K %u %.3f %.3f %.3f %.4f %.4f %.4f", SENSOR_TCA_CH[0], ACC_ERR_OFF[0],
                         ACC_ERR_OFF[1], ACC_ERR_OFF[2], ACC_ERR_SCALE[0], ACC_ERR_SCALE[1], ACC_ERR_SCALE[2]);
                typeLine(b); }, false},
    {2.4, [&] { typeSerial('r'); }, false},
    {2.8, [&] { typeSerial('r'); typeSerial('b'); }, false},
    {2.0, [&] { phoneConnect(247); phoneSubscribe(SIGNOVA_EVENT_UUID); phoneSubscribe(SIGNOVA_FRAME_UUID);
                sHello = phoneCmd(proto::CMD_HELLO);
                uint32_t ep = 1765700000; int16_t tz = 420;   // 2025-12-14 08:13:20 UTC, WIB
                std::vector<uint8_t> p(6); memcpy(p.data(), &ep, 4); memcpy(p.data() + 4, &tz, 2);
                sTime = phoneCmd(proto::CMD_SET_TIME, p);
                sStart = phoneCmd(proto::CMD_STREAM_START); }, false},
#if HAS_OLED
    {4.2, [&] { std::string t = "Apakah maksud Anda MAKAN?"; std::vector<uint8_t> p{1}; p.insert(p.end(), t.begin(), t.end());
                sTxt = phoneCmd(proto::CMD_DISPLAY_TEXT, p); }, false},
#else
    {4.2, [&] { sTxt = phoneCmd(proto::CMD_DISPLAY_TEXT, {1, 'x'}); }, false},
#endif
    {4.5, [&] { sPlay = phoneCmd(proto::CMD_PLAY, {0, 2, 3, 0, 4, 0}); }, false},
    {5.0, [&] { sVol = phoneCmd(proto::CMD_SET_VOLUME, {31}); sBad = phoneCmd(0x7F); }, false},
    {6.2, [&] { phoneCmd(proto::CMD_PLAY, {0, 1, 99, 0}); }, false},
#if HAS_DFPLAYER
    {7.5, [&] { typeLine("p AB"); }, false},   // serial: spell A B = 0101 0102
#endif
  };
  if (IS_RIGHT) {
    simhw::g_press[0].push_back({3.5, 3.65});    // B1 short
    simhw::g_press[1].push_back({4.0, 5.5});     // B2 long (1.5 s)
    steps.push_back({6.0, [&] { std::lock_guard<std::mutex> g(g_hwM); g_mpu[RING_CH].present = false; }, false});
    steps.push_back({6.6, [&] { std::lock_guard<std::mutex> g(g_hwM); g_mpu[RING_CH].present = true; g_mpu[RING_CH].reset(); }, false});
    steps.push_back({4.8, [&] { sCalMove = phoneCmd(proto::CMD_GYRO_CAL); }, false});
    if (g_ptyFd < 0) {   // with SIM_PTY the tool owns the serial CSV toggle
      steps.push_back({7.0, [&] { typeSerial('s'); }, false});
      steps.push_back({7.4, [&] { typeSerial('s'); }, false});
    }
    steps.push_back({8.3, [&] { sCalStill = phoneCmd(proto::CMD_GYRO_CAL); }, false});
    steps.push_back({9.6, [&] { phoneDisconnect(); }, false});
    steps.push_back({9.9, [&] { phoneConnect(23); phoneSubscribe(SIGNOVA_EVENT_UUID); phoneSubscribe(SIGNOVA_FRAME_UUID);
                                sStart23 = phoneCmd(proto::CMD_STREAM_START); }, false});
  }

  while (simhw::nowUs() / 1e6 < END) {
    double t = simhw::nowUs() / 1e6;
    for (auto& s : steps) if (!s.done && t >= s.t) { s.done = true; s.f(); }
    loop();
  }

  // =================================================================== evaluation
  printf("\n== Pemeriksaan\n");
  std::vector<Notif> frames;
  { std::lock_guard<std::mutex> g(g_notifM); frames = g_frames; }
  auto calEv = eventsOf(proto::EV_GYRO_CAL);

  // boot
  bool sixOk = true;
  for (auto& l : simhw::g_serOut) if (l.second.find("TIDAK ADA") != std::string::npos) sixOk = false;
  check(sixOk && imu::bootMask() == 0x3F, "boot: 6 sensor terdeteksi", "mask 0x%02X", imu::bootMask());
  double calOkT = -1;
  for (auto& l : simhw::g_serOut) if (calOkT < 0 && l.second.find("hasil kalibrasi gyro: OK") != std::string::npos) calOkT = l.first;
  check(calOkT > 0 && calOkT < (IS_3ESP ? 2.95 : 2.6), "kalibrasi gyro saat boot berhasil", "pada t=%.2f s", calOkT);

  // accelerometer calibration: stored, applied, raw stream
  {
    bool stored = false, listed = false;
    int rawLines = 0, badRaw = 0;
    char want[32];
    snprintf(want, sizeof(want), "[ACC] tersimpan ch%u", SENSOR_TCA_CH[0]);
    char wantList[32];
    snprintf(wantList, sizeof(wantList), "[ACC]   ch%u offset", SENSOR_TCA_CH[0]);
    for (auto& l : simhw::g_serOut) {
      if (l.second.find(want) == 0) stored = true;
      if (l.second.find(wantList) == 0) listed = true;
      if (l.second.rfind("A,", 0) == 0) {
        rawLines++;
        int commas = 0;
        for (char ch : l.second) commas += ch == ',';
        if (commas != 24) badRaw++;
      }
    }
    check(stored && listed, "kalibrasi accel: perintah K disimpan ke flash dan terdaftar (perintah b)");
    check(rawLines >= 7 && rawLines <= 13 && badRaw == 0, "aliran accel mentah (perintah r) 25 Hz, 25 kolom",
          "%d baris, %d salah format", rawLines, badRaw);
  }

  // HELLO
  auto hellos = eventsOf(proto::EV_HELLO);
  proto::HelloPayload h{};
  if (!hellos.empty()) memcpy(&h, hellos[0].d.data() + 2, sizeof(h));
  check(!hellos.empty() && ackStatus(proto::CMD_HELLO, sHello) == 0 && h.side == (IS_RIGHT ? 1 : 0) &&
        h.caps == (IS_RIGHT ? 7 : 0) && h.rate_hz == 50 && h.acc_fs_g == 8 && h.min_mtu == 73 && h.n_sensors == 6,
        "HELLO", "side %u caps %u rate %u acc_fs %ug min_mtu %u", h.side, h.caps, h.rate_hz, h.acc_fs_g, h.min_mtu);
  check(ackStatus(proto::CMD_STREAM_START, sStart) == 0, "STREAM_START diterima (MTU 247)");
  check(ackStatus(proto::CMD_SET_TIME, sTime) == 0, "SET_TIME diterima");

  // frame stream: rate, continuity, completeness (first connection only)
  std::vector<proto::FramePkt> fs;
  std::vector<double> ft;
  double t1 = IS_RIGHT ? 9.55 : END;
  uint8_t nodeBMask = 0;   // slots on node B (left 3 ESP)
  for (int i = 0; i < 6; i++) if (IS_3ESP && SENSOR_TCA_CH[i] >= 4) nodeBMask |= 1u << i;
#if IS_3ESP && !IS_NODE
  const double B_OFF = NODE_B_OFF, B_ON = NODE_B_ON;
#else
  const double B_OFF = 1e9, B_ON = 1e9;
#endif
  for (auto& n : frames) if (n.t < t1) { fs.push_back(asFrame(n)); ft.push_back(n.t); }
  int gaps = 0, badSize = 0;
  for (auto& n : frames) if (n.d.size() != sizeof(proto::FramePkt)) badSize++;
  for (size_t k = 1; k < fs.size(); k++) if ((uint16_t)(fs[k].seq - fs[k - 1].seq) != 1) gaps++;
  double rate = fs.size() > 1 ? (fs.size() - 1) / (fs.back().t_us / 1e6 - fs.front().t_us / 1e6) : 0;
  check(fabs(rate - 50) < 0.5 && gaps == 0 && badSize == 0, "aliran frame 50 Hz tanpa celah",
        "%zu frame, %.2f Hz (waktu sampel), %d celah seq", fs.size(), rate, gaps);
  int full = 0, partial = 0;
  for (size_t k = 0; k < fs.size(); k++) {
    double t = fs[k].t_us / 1e6;
    bool inFault = (IS_RIGHT && t > 5.9 && t < 6.6 + SENSOR_RETRY_MS / 1000.0 + 0.05) || (t > B_OFF - 0.05 && t < B_ON + 1.0);
    if (!inFault) (fs[k].ok_mask == 0x3F ? full : partial)++;
  }
  check(partial == 0, "semua 6 sensor valid di luar uji cabut", "%d frame lengkap, %d tidak", full, partial);

  // gyro bias removed while still
  float gStill = 0; int nStill = 0; Vec3 aStill = v3(0, 0, 0);
  for (auto& p : fs) {
    double t = p.t_us / 1e6;
    if (t > 2.4 && t < 2.95) {
      Vec3 g = v3(p.gyro[0] / 500.0f, p.gyro[1] / 500.0f, p.gyro[2] / 500.0f);
      gStill = fmaxf(gStill, norm(g)); nStill++;
      aStill = add(aStill, v3(p.acc[0] / 100.0f, p.acc[1] / 100.0f, p.acc[2] / 100.0f));
    }
  }
  if (nStill) aStill = scale(aStill, 1.0f / nStill);
  check(nStill > 0 && gStill < 0.012f, "bias gyro terkoreksi (tangan diam)", "|gyro palm| maks %.4f rad/s, bias disisipkan %.3f rad/s",
        gStill, norm(injectedBias(0)));
  check(fabsf(aStill.x) < 0.1f && fabsf(aStill.y) < 0.1f && fabsf(aStill.z - GRAVITY) < 0.1f, "acc palm diam = gravitasi +Z",
        "(%.2f, %.2f, %.2f) m/s^2", aStill.x, aStill.y, aStill.z);

  // fusion accuracy, app-style pose calibration at t = 2.5 s (hand flat, still)
  int calIdx = -1;
  for (size_t k = 0; k < fs.size(); k++) if (fs[k].t_us / 1e6 >= 2.7) { calIdx = (int)k; break; }
  float relErr[6] = {}, palmErr = 0, gyroSq = 0;
  int nG = 0;
  if (calIdx >= 0) {
    const proto::FramePkt& c = fs[calIdx];
    for (size_t k = calIdx; k < fs.size(); k++) {
      const proto::FramePkt& p = fs[k];
      float t = p.t_us / 1e6f;
      for (int i = 1; i < 6; i++) {
        if (IS_RIGHT && i == 4 && t > 5.9f) continue;   // ring re-initialised: checked separately
        if ((nodeBMask >> i & 1) && t > B_OFF - 0.05) continue;   // node B reconnected: checked separately
        Quat refRel = mul(conj(fq(c, 0)), fq(c, i)), rel = mul(conj(fq(p, 0)), fq(p, i));
        float e = angleBetween(mul(conj(refRel), rel), truthRel(i, t)) / DEG;
        if (getenv("SIM_DEBUG") && e > 3.0f) printf("         (debug) t=%.3f slot %d err %.1f\n", t, i, e);
        relErr[i] = fmaxf(relErr[i], e);
      }
      palmErr = fmaxf(palmErr, angleBetween(mul(conj(fq(c, 0)), fq(p, 0)), truthPalm(t)) / DEG);
      if (t > MOVE_A && t < MOVE_B) {
        Vec3 g = v3(p.gyro[0] / 500.0f, p.gyro[1] / 500.0f, p.gyro[2] / 500.0f);
        Vec3 e = sub(g, truthGyro(0, t));
        gyroSq += dot(e, e); nG++;
      }
    }
  }
  float relMax = 0;
  for (int i = 1; i < 6; i++) relMax = fmaxf(relMax, relErr[i]);
  check(relMax < 4.0f, "q_rel jari terkalibrasi vs kebenaran (gerak 5 s, tekuk s.d. 90 deg)",
        "galat maks jempol %.1f telunjuk %.1f tengah %.1f manis %.1f kelingking %.1f deg", relErr[1], relErr[2], relErr[3], relErr[4], relErr[5]);
  check(palmErr < 6.0f, "orientasi palm terkalibrasi vs kebenaran", "galat maks %.1f deg (termasuk drift yaw)", palmErr);
  check(nG > 0 && sqrtf(gyroSq / nG) < 0.03f, "gyro palm di paket = kecepatan sudut sebenarnya", "RMS galat %.4f rad/s", nG ? sqrtf(gyroSq / nG) : -1.0f);

  check(eventsOf(proto::EV_STATUS).size() >= (size_t)((t1 - 2.0) * 0.9), "STATUS tiap ~1 s", "%zu STATUS", eventsOf(proto::EV_STATUS).size());
  check(ackStatus(proto::CMD_SET_VOLUME, sVol) == (IS_RIGHT ? proto::ACK_BAD_PARAM : proto::ACK_UNSUPPORTED) && ackStatus(0x7F, sBad) == proto::ACK_UNKNOWN_CMD,
        "perintah salah ditolak", "SET_VOLUME 31 -> %d, cmd 0x7F -> %d", ackStatus(proto::CMD_SET_VOLUME, sVol), ackStatus(0x7F, sBad));
  check(g_i2cViolations == 0, "bus I2C tidak pernah dipakai dua thread bersamaan", "%d pelanggaran dari %d transaksi", g_i2cViolations.load(), g_i2cTransactions.load());
  uint32_t cycles = (uint32_t)(END * SAMPLE_RATE_HZ);
  check(imu::overruns() < cycles / 50, "siklus sensor terlewat < 2%", "%u dari ~%u", imu::overruns(), cycles);

#if HAS_BUTTONS
  auto btn = eventsOf(proto::EV_BUTTON);
  std::string seqs;
  for (auto& b : btn) { char x[32]; snprintf(x, sizeof(x), "B%u:%s@%.2f ", b.d[2], b.d[3] == 2 ? "tahan" : "tekan", b.t); seqs += x; }
  check(btn.size() == 2 && btn[0].d[2] == 1 && btn[0].d[3] == 1 && btn[1].d[2] == 2 && btn[1].d[3] == 2 && btn[1].t < 5.2,
        "tombol: B1 tekan, B2 tahan (dikirim saat masih ditahan)", "%s", seqs.c_str());
#endif
#if HAS_OLED
  {
    std::lock_guard<std::mutex> g(g_oledM);
    bool txt = g_oledStrings.count("Apakah maksud Anda") || g_oledStrings.count("Apakah maksud");
    bool prompt = g_oledStrings.count("B1: YA   B2: BUKAN");
    bool clock = g_oledStrings.count("15:13");
    bool btnFb = g_oledStrings.count("B1 tekan") && g_oledStrings.count("B2 tahan");
    std::string all;
    for (auto& s : g_oledStrings) all += "\"" + s.first + "\" ";
    check(ackStatus(proto::CMD_DISPLAY_TEXT, sTxt) == 0 && txt && prompt, "OLED: teks dari HP + petunjuk YA/BUKAN");
    check(clock && btnFb, "OLED: jam dari SET_TIME (15:13 WIB) + umpan balik tombol");
    printf("         teks OLED yang pernah tampil: %s\n", all.c_str());
    check(g_oledRows > 0, "OLED: baris dikirim lewat bus bersama", "%d baris", g_oledRows.load());
  }
#else
  check(ackStatus(proto::CMD_DISPLAY_TEXT, sTxt) == proto::ACK_UNSUPPORTED && ackStatus(proto::CMD_PLAY, sPlay) == proto::ACK_UNSUPPORTED,
        "jam kiri menolak perintah layar/audio (UNSUPPORTED)");
#endif
#if HAS_DFPLAYER
  {
    auto au = eventsOf(proto::EV_AUDIO);
    std::string s;
    for (auto& a : au) { char x[24]; snprintf(x, sizeof(x), "%u:%u ", a.d[2], a.d[3] | (a.d[4] << 8)); s += x; }
    std::vector<std::pair<int, int>> seq;   // (state, id) of the PLAY {3, 4} / {99} part
    for (auto& a : au) { int id = a.d[3] | (a.d[4] << 8); if (id < 100) seq.push_back({a.d[2], id}); }
    auto at = [&](size_t i, int st, int id) { return seq.size() > i && seq[i].first == st && seq[i].second == id; };
#ifdef SIM_DFP_NO_BUSY   // 0004 is still playing when PLAY 99 replaces it
    bool order = at(0, 1, 3) && at(1, 2, 3) && at(2, 1, 4) && at(3, proto::AUD_STOPPED, 4);
#else
    bool order = at(0, 1, 3) && at(1, 2, 3) && at(2, 1, 4) && at(3, 2, 4);
#endif
    bool missing = false;
    for (auto& a : au)
      if (a.d[2] == proto::AUD_ERROR && (a.d[3] | (a.d[4] << 8)) == 99 && a.d.size() == 6 && a.d[5] == 6) missing = true;
    int plays = 0;
    for (auto& c : simhw::g_dfpCmds) if (c.first == dfp::CMD_PLAY_MP3 && c.second < 100) plays++;
    check(ackStatus(proto::CMD_PLAY, sPlay) == 0 && order && plays == 3, "DFPlayer: antrean 0003 lalu 0004, event mulai/selesai",
          "event (state:id) %s", s.c_str());
    check(missing, "DFPlayer: trek yang tidak ada -> event galat dengan alasan 6 (file tidak ada)");
    // serial "p AB": 0101 then 0102, each played to its end (a repeated "finished" must not cut B short),
    // B starts right after A (no 1.5 s wait for a BUSY pin that never moves)
    double s1 = -1, d1 = -1, s2 = -1, d2 = -1;
    for (auto& a : au) {
      int id = a.d[3] | (a.d[4] << 8);
      double& slot = id == 101 ? (a.d[2] == 1 ? s1 : d1) : id == 102 ? (a.d[2] == 1 ? s2 : d2) : s1;
      if ((id == 101 || id == 102) && (a.d[2] == 1 || a.d[2] == 2) && slot < 0) slot = a.t;
    }
    bool lettersOk = s1 > 0 && d1 > s1 + 0.4 && s2 >= d1 && s2 < s1 + 0.9 && d2 > s2 + 0.4;
    check(lettersOk, "serial p AB: huruf 0101 lalu 0102, masing-masing utuh, tanpa jeda panjang",
          "A %.2f-%.2f s, B %.2f-%.2f s", s1, d1, s2, d2);
#ifdef SIM_DFP_NO_BUSY
    bool noBusy = false;
    for (auto& l : simhw::g_serOut) if (l.second.find("[DFP] pin BUSY tidak pernah turun") == 0) noBusy = true;
    check(noBusy, "DFPlayer tanpa pin BUSY: terdeteksi, selesai trek dari pesan modul");
#endif
    bool oledMsg = false;
    { std::lock_guard<std::mutex> g(g_oledM); oledMsg = g_oledStrings.count("Audio: file tidak ada") > 0; }
    check(oledMsg, "OLED menampilkan alasan galat audio");
    bool ready = false;
    for (auto& l : simhw::g_serOut) if (l.second.find("[DFP] siap: kartu SD berisi 12 file") == 0) ready = true;
    check(ready, "DFPlayer: firmware menunggu modul siap lalu membaca isi kartu SD");
  }
#endif
  if (IS_RIGHT) {
    // ring finger unplugged 6.0-6.6 s
    bool dropped = false, back = false, resetFlag = false;
    for (auto& p : fs) {
      double t = p.t_us / 1e6;
      if (t > 6.2 && t < 6.55 && !(p.ok_mask & 0x10)) dropped = true;
      if (t > 6.6 + SENSOR_RETRY_MS / 1000.0 + 0.05 && (p.ok_mask & 0x10)) back = true;
      if (t > 6.5 && t < 7.5 && (p.flags & proto::FF_SENSOR_RESET)) resetFlag = true;
    }
    check(dropped && back && resetFlag, "sensor manis dicabut lalu dipasang: bit ok hilang, kembali, flag reset", "reinit %u", imu::reinits());
    // q_rel of the ring after re-init (needs pose re-calibration in the app because its yaw restarted)
    float ringErr = 0;
    for (size_t k = calIdx; k < fs.size(); k++) {
      float t = fs[k].t_us / 1e6f;
      if (t < 6.6f + SENSOR_RETRY_MS / 1000.0f + 0.6f) continue;   // 0.6 s for the tilt to settle after re-seed
      Quat refRel = mul(conj(fq(fs[calIdx], 0)), fq(fs[calIdx], 4)), rel = mul(conj(fq(fs[k], 0)), fq(fs[k], 4));
      float e = angleBetween(mul(conj(refRel), rel), truthRel(4, t)) / DEG;
      ringErr = fmaxf(ringErr, e);
      if (getenv("SIM_DEBUG") && k % 5 == 0) printf("         (debug) t=%.2f ring err %.1f deg, bend %.0f\n", t, e, bend(4, t) / DEG);
    }
    check(ringErr < 4.0f, "jari manis dipasang ulang: q_rel tetap terkalibrasi tanpa kalibrasi ulang", "galat maks %.1f deg (mulai 0,6 s setelah tersambung)", ringErr);

    int csv = 0, badCsv = 0;
    for (auto& l : simhw::g_serOut) {
      if (l.second.empty() || !(l.second[0] >= '0' && l.second[0] <= '9')) continue;
      csv++;
      int commas = 0;
      for (char ch : l.second) commas += ch == ',';
      if (commas != 30) badCsv++;
    }
    if (g_ptyFd < 0) check(csv >= 15 && csv <= 25 && badCsv == 0, "CSV serial (perintah s) 31 kolom, 50 baris/s", "%d baris, %d salah format", csv, badCsv);

    std::string cs;
    for (auto& e : calEv) { char x[24]; snprintf(x, sizeof(x), "%u@%.2f ", e.d[2], e.t); cs += x; }
    bool moved = false, stillOk = false;
    for (auto& e : calEv) {
      if (e.t > 4.8 && e.t < 7.2 && e.d[2] == proto::CAL_MOVED) moved = true;
      if (e.t > 8.3 && e.d[2] == proto::CAL_OK) stillOk = true;
    }
    check(moved && stillOk, "GYRO_CAL: ditolak saat bergerak, OK saat diam", "hasil@waktu %s", cs.c_str());

    int after = 0;
    for (auto& n : frames) if (n.t > 9.65) after++;
    check(after == 0, "putus BLE -> streaming berhenti, MTU 23 -> STREAM_START ditolak",
          "frame setelah putus %d, ACK MTU kecil %d", after, ackStatus(proto::CMD_STREAM_START, sStart23));
    check(ackStatus(proto::CMD_STREAM_START, sStart23) == proto::ACK_MTU_TOO_SMALL, "STREAM_START dengan MTU 23 -> status 4");
  }

#if IS_3ESP && !IS_NODE
  {
    // node B (2 sensors) off-air 4.0-4.6 s: bits drop, come back after the reconnection, fusion re-seeded
    bool dropped = false, back = false, resetFlag = false, othersOk = true;
    double backT = -1;
    for (auto& p : fs) {
      double t = p.t_us / 1e6;
      if (t > B_OFF + 0.4 && t < B_ON - 0.05 && !(p.ok_mask & nodeBMask)) dropped = true;
      if (t > B_OFF + 0.4 && t < B_ON - 0.05 && (p.ok_mask & ~nodeBMask & 0x3F) != (~nodeBMask & 0x3F)) othersOk = false;
      if (t > B_ON && (p.ok_mask & nodeBMask) == nodeBMask) { back = true; if (backT < 0) backT = t; }
      if (t > B_ON && t < B_ON + 2.0 && (p.flags & proto::FF_SENSOR_RESET)) resetFlag = true;
    }
    check(dropped && othersOk && back && resetFlag && backT < B_ON + 1.0,
          "ESP-B putus 0,6 s: 2 sensornya hilang, sensor lain tetap, tersambung lagi + flag reset",
          "kembali pada t=%.2f s (%.2f s setelah ESP-B menyala lagi), reinit %u", backT, backT - B_ON, imu::reinits());
    float err = 0;
    for (size_t k = calIdx; k < fs.size(); k++) {
      float t = fs[k].t_us / 1e6f;
      if (t < backT + 0.6f) continue;
      for (int i = 1; i < 6; i++) {
        if (!(nodeBMask >> i & 1)) continue;
        Quat refRel = mul(conj(fq(fs[calIdx], 0)), fq(fs[calIdx], i)), rel = mul(conj(fq(fs[k], 0)), fq(fs[k], i));
        float e = angleBetween(mul(conj(refRel), rel), truthRel(i, t)) / DEG;
        err = fmaxf(err, e);
        if (getenv("SIM_DEBUG") && k % 3 == 0) printf("         (debug) t=%.2f slot %d err %.1f bend %.0f\n", t, i, e, bend(i, t) / DEG);
      }
    }
    // Re-seeding takes gravity from the finger's accelerometer: linear acceleration at that moment (here up to
    // 2.5 m/s^2 = 14 deg) becomes a heading error, as on the right watch (SIM_NO_LIN=1: < 4 deg).
    const float lim = getenv("SIM_NO_LIN") ? 4.0f : 16.0f;
    check(backT > 0 && err < lim, "jari di ESP-B setelah tersambung lagi: q_rel tetap terkalibrasi",
          "galat maks %.1f deg (batas %.0f: seed dari accelerometer saat tangan berakselerasi)", err, lim);
    int sent = g_node[0].sent + g_node[1].sent, drop = g_node[0].dropped + g_node[1].dropped;
    typeSerial('i');
    for (int w = 0; w < 50; w++) loop();
    uint32_t late, total;
    imu::lateStats(late, total);
    check(total > 0 && late * 50 < total, "data jari yang terlambat dari jeda frame < 2 %", "%u dari %u (jeda %u ms)", late, total,
          (unsigned)NODE_FRAME_DELAY_MS);
    printf("         (BLE tiruan: %d paket terkirim, %d sengaja hilang, %d tertunda +80 ms, ESP-B tersambung %d x)\n", sent, drop,
           g_node[0].hiccups + g_node[1].hiccups, g_node[1].connects);
  }
#endif
  check(g_truncated == 0, "tidak ada notifikasi melebihi MTU", "%d", g_truncated);

  printf("\n== %d OK, %d GAGAL\n", g_pass, g_fail);
  fflush(stdout);
  std::_Exit(g_fail ? 1 : 0);   // the sensor thread never ends
}
#else
static int hubMain() { return 0; }
#endif
