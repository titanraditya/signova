// Node firmware of the left glove built from three ESP32-C3 (node A or node B; build.sh sets SIGNOVA_NODE_ID).
// Reads its two MPU6050 (0x68 = AD0 GND, 0x69 = AD0 3V3) at 100 Hz and sends the raw registers to the hub over
// BLE (node_proto.h). No fusion, no calibration here: everything happens on the hub, like for its own sensors.
#include "config.h"
#if IS_NODE
#include <NimBLEDevice.h>
#include <atomic>
#include "i2c_bus.h"
#include "imu_backend.h"
#include "node_proto.h"
#include "node_main.h"

namespace node {

using namespace nproto;

static const uint8_t ADDR[N_PER_NODE] = {MPU_ADDR, (uint8_t)(MPU_ADDR + 1)};
struct Sens {
  bool up = false;
  uint8_t failStreak = 0;
  uint32_t lastTryMs = 0;
  uint8_t who = 0;
  uint32_t reinits = 0;
};
static Sens s_s[N_PER_NODE];
static NimBLECharacteristic* s_data = nullptr;
static std::atomic<bool> s_conn{false}, s_sub{false};
static std::atomic<uint16_t> s_mtu{23};
static std::atomic<uint32_t> s_sent{0}, s_notifyFail{0}, s_cycles{0}, s_busBusy{0}, s_readFail{0};
static portMUX_TYPE s_mux = portMUX_INITIALIZER_UNLOCKED;
static int16_t s_lastRaw[N_PER_NODE][6] = {};
static uint8_t s_lastValid = 0;
static bool s_rawStream = false;

#if defined(CONFIG_FREERTOS_UNICORE) && CONFIG_FREERTOS_UNICORE
static constexpr int SAMPLE_CORE = 0;
#else
static constexpr int SAMPLE_CORE = 1;
#endif

class ServerCb : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer* srv, NimBLEConnInfo& info) override {
    s_mtu = info.getMTU();
    s_conn = true;
    srv->updateConnParams(info.getConnHandle(), NODE_CONN_MIN_INT, NODE_CONN_MAX_INT, 0, NODE_SUPERVISION_TO);
  }
  void onDisconnect(NimBLEServer*, NimBLEConnInfo&, int) override {
    s_conn = false;
    s_sub = false;
    s_mtu = 23;
  }
  void onMTUChange(uint16_t mtu, NimBLEConnInfo&) override { s_mtu = mtu; }
};
class SubCb : public NimBLECharacteristicCallbacks {
  void onSubscribe(NimBLECharacteristic*, NimBLEConnInfo&, uint16_t v) override { s_sub = (v & 1) != 0; }
};
static ServerCb s_serverCb;
static SubCb s_subCb;

static void sampleTask(void*) {
  const TickType_t period = pdMS_TO_TICKS(1000 / SAMPLE_RATE_HZ);
  TickType_t last = xTaskGetTickCount();
  NodePkt pkt{};
  uint8_t k = 0, pendingReset = 0;
  uint16_t seq = 0;
  for (;;) {
    vTaskDelayUntil(&last, period);
    s_cycles++;
    if (k == 0) { memset(&pkt, 0, sizeof(pkt)); pkt.t_us = micros(); }
    if (bus::lock(4)) {
      uint32_t nowMs = millis();
      for (uint8_t s = 0; s < N_PER_NODE; s++) {
        Sens& x = s_s[s];
        if (x.up) {
          if (mpu::readRaw(ADDR[s], pkt.raw[k][s])) { setValid(pkt.valid, k, s); x.failStreak = 0; }
          else { s_readFail++; if (++x.failStreak >= SENSOR_FAIL_THRESHOLD) { x.up = false; x.lastTryMs = nowMs; } }
        } else if (nowMs - x.lastTryMs >= SENSOR_RETRY_MS) {
          x.lastTryMs = nowMs;
          if (mpu::configure(ADDR[s], &x.who)) { x.up = true; x.failStreak = 0; x.reinits++; pendingReset |= 1u << s; }
        }
      }
      bus::unlock();
    } else {
      s_busBusy++;
    }
    portENTER_CRITICAL(&s_mux);
    memcpy(s_lastRaw, pkt.raw[k], sizeof(s_lastRaw));
    s_lastValid = (uint8_t)((pkt.valid >> (k * N_PER_NODE)) & 3u);
    portEXIT_CRITICAL(&s_mux);
    if (++k < SAMPLES_PER_PKT) continue;
    k = 0;
    pkt.type = PKT_NODE;
    pkt.version = VERSION;
    pkt.node_id = SIGNOVA_NODE_ID;
    pkt.seq = seq++;
    pkt.reset = pendingReset;
    pendingReset = 0;
    if (s_conn && s_sub && s_mtu >= NODE_MIN_MTU) {
      if (s_data->notify(reinterpret_cast<const uint8_t*>(&pkt), sizeof(pkt))) s_sent++;
      else s_notifyFail++;
    }
  }
}

static void printInfo() {
  Serial.printf("[INFO] Signova node %s (%s) fw %u.%u, MAC %s\n", SIGNOVA_NODE_ID ? "B" : "A", NODE_NAME[SIGNOVA_NODE_ID],
                FW_MAJOR, FW_MINOR, NimBLEDevice::getAddress().toString().c_str());
  for (uint8_t s = 0; s < N_PER_NODE; s++)
    Serial.printf("       sensor 0x%02X: %s (WHO_AM_I 0x%02X), dipasang ulang %lu x\n", ADDR[s],
                  s_s[s].up ? "OK" : "TIDAK ADA", s_s[s].who, (unsigned long)s_s[s].reinits);
  Serial.printf("       ESP utama %s, MTU %u, langganan %d | paket terkirim %lu gagal %lu | siklus %lu, baca gagal %lu, bus sibuk %lu\n",
                s_conn ? "tersambung" : "BELUM tersambung", s_mtu.load(), (int)s_sub, (unsigned long)s_sent,
                (unsigned long)s_notifyFail, (unsigned long)s_cycles, (unsigned long)s_readFail, (unsigned long)s_busBusy);
}

static void scanBus() {
  if (!bus::lock(200)) { Serial.println("[SCAN] bus sibuk"); return; }
  Serial.printf("[SCAN] bus I2C (SDA GPIO%d, SCL GPIO%d):", PIN_I2C_SDA, PIN_I2C_SCL);
  bool any = false;
  for (uint8_t a = 0x08; a < 0x78; a++)
    if (bus::probe(a)) { Serial.printf(" 0x%02X", a); any = true; }
  Serial.println(any ? "   (harus ada 0x68 dan 0x69)" : " tidak ada perangkat (cek daya, SDA/SCL)");
  bus::unlock();
}

void setup() {
  Serial.begin(115200);
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 1500) delay(10);
  Serial.printf("\n[BOOT] Signova node %s jam KIRI 3 ESP (%s), fw %u.%u\n", SIGNOVA_NODE_ID ? "B" : "A",
                NODE_NAME[SIGNOVA_NODE_ID], FW_MAJOR, FW_MINOR);
  bus::begin();
  bus::lock(1000);
  for (uint8_t s = 0; s < N_PER_NODE; s++) mpu::resetDevice(ADDR[s]);
  delay(100);
  for (uint8_t s = 0; s < N_PER_NODE; s++) {
    s_s[s].up = mpu::configure(ADDR[s], &s_s[s].who);
    s_s[s].lastTryMs = millis();
  }
  bus::unlock();
  for (uint8_t s = 0; s < N_PER_NODE; s++)
    Serial.printf("[NODE] sensor 0x%02X: %s (WHO_AM_I 0x%02X)\n", ADDR[s], s_s[s].up ? "OK" : "TIDAK ADA", s_s[s].who);
  if (!s_s[0].up || !s_s[1].up) {
    Serial.println("[NODE] PERHATIAN: tiap ESP butuh satu MPU dengan AD0 ke GND (0x68) dan satu dengan AD0 ke 3V3 (0x69).");
    scanBus();
  }

  NimBLEDevice::init(NODE_NAME[SIGNOVA_NODE_ID]);
  NimBLEDevice::setMTU(BLE_MTU);
  NimBLEDevice::setPower(6);
  NimBLEServer* srv = NimBLEDevice::createServer();
  srv->setCallbacks(&s_serverCb, false);
  srv->advertiseOnDisconnect(true);
  NimBLEService* svc = srv->createService(SIGNOVA_NODE_SVC_UUID);
  s_data = svc->createCharacteristic(SIGNOVA_NODE_DATA_UUID, NIMBLE_PROPERTY::NOTIFY);
  s_data->setCallbacks(&s_subCb);
  NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
  adv->addServiceUUID(SIGNOVA_NODE_SVC_UUID);
  NimBLEAdvertisementData scan;
  scan.setName(NODE_NAME[SIGNOVA_NODE_ID]);   // the name does not fit next to the 128-bit UUID
  adv->setScanResponseData(scan);
  adv->enableScanResponse(true);
  adv->start();
  Serial.printf("[BLE] iklan sebagai \"%s\", MAC %s\n", NODE_NAME[SIGNOVA_NODE_ID], NimBLEDevice::getAddress().toString().c_str());
  xTaskCreatePinnedToCore(sampleTask, "sample", 4096, nullptr, 5, nullptr, SAMPLE_CORE);
  Serial.println("[NODE] siap. Ketik h untuk bantuan.");
}

void loop() {
  static uint32_t lastWait = 0, lastRaw = 0;
  static bool wasConn = false;
  uint32_t now = millis();
  if (s_conn != wasConn) {
    wasConn = s_conn;
    Serial.printf("[BLE] ESP utama %s\n", wasConn ? "tersambung" : "TERPUTUS");
  }
  if (!s_conn && now - lastWait >= 5000) {
    lastWait = now;
    Serial.println("[NODE] menunggu ESP utama (Signova-L) menyambung...");
  }
  if (s_rawStream && now - lastRaw >= 100) {   // "R,<valid>,<2 x ax ay az gx gy gz>" register units
    lastRaw = now;
    int16_t r[N_PER_NODE][6];
    uint8_t v;
    portENTER_CRITICAL(&s_mux);
    memcpy(r, s_lastRaw, sizeof(r));
    v = s_lastValid;
    portEXIT_CRITICAL(&s_mux);
    Serial.printf("R,%u,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d\n", v, r[0][0], r[0][1], r[0][2], r[0][3], r[0][4], r[0][5],
                  r[1][0], r[1][1], r[1][2], r[1][3], r[1][4], r[1][5]);
  }
  while (Serial.available()) {
    switch (Serial.read()) {
      case 'i': printInfo(); break;
      case 'c': scanBus(); break;
      case 'r': s_rawStream = !s_rawStream; Serial.printf("[RAW] %s\n", s_rawStream ? "ON" : "OFF"); break;
      case 'h': Serial.println("[HELP] i=info, c=scan I2C, r=data mentah 10 Hz on/off"); break;
      default: break;
    }
  }
  delay(5);
}

}  // namespace node
#endif
