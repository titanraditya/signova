#include "nodes.h"
#if IS_3ESP && !IS_NODE
#include <NimBLEDevice.h>
#include <atomic>

namespace nodes {

using namespace nproto;

struct NodeRt {
  NimBLEClient* client = nullptr;
  NimBLEAddress addr;
  std::atomic<bool> found{false}, connected{false};
  std::atomic<uint8_t> seenMask{0};
  std::atomic<uint16_t> mtu{23}, handle{0xFFFF};
  std::atomic<uint32_t> packets{0}, lost{0}, badPkts{0}, queueDrop{0}, connects{0}, lastPktMs{0}, resets{0};
  SeqTracker seq;
  ClockMap clock;
  QueueHandle_t q = nullptr;
  std::string mac;
};
static NodeRt s_n[N_NODES];
static const NimBLEUUID SVC_UUID(SIGNOVA_NODE_SVC_UUID);

static bool macAllowed(uint8_t k, const NimBLEAddress& a) {
  return NODE_MAC[k][0] == 0 || a.toString() == std::string(NODE_MAC[k]);
}

class ScanCb : public NimBLEScanCallbacks {
  void onResult(const NimBLEAdvertisedDevice* d) override {
    if (!d->isAdvertisingService(SVC_UUID)) return;
    const std::string name = d->getName();
    for (uint8_t k = 0; k < N_NODES; k++) {
      NodeRt& n = s_n[k];
      if (name != NODE_NAME[k] || n.connected || n.found || !macAllowed(k, d->getAddress())) continue;
      n.addr = d->getAddress();
      n.found = true;   // published after addr
    }
  }
};

class ClientCb : public NimBLEClientCallbacks {
 public:
  uint8_t k = 0;
  void onDisconnect(NimBLEClient*, int) override {
    s_n[k].connected = false;
    s_n[k].found = false;
  }
};

static ScanCb s_scanCb;
static ClientCb s_clientCb[N_NODES];

// NimBLE host task: split one notification into samples
static void onData(uint8_t k, const uint8_t* d, size_t len) {
  NodeRt& n = s_n[k];
  const uint32_t arrival = micros();
  NodePkt p;
  if (!parse(d, len, p) || p.node_id != k) { n.badPkts++; return; }
  n.clock.update(p.t_us, arrival);
  n.packets++;
  n.lastPktMs = millis();
  const uint16_t gap = n.seq.gap(p.seq);
  n.lost += gap;
  if (p.reset) n.resets++;
  for (uint8_t j = 0; j < SAMPLES_PER_PKT; j++) {
    Sample s{};
    for (uint8_t i = 0; i < N_PER_NODE; i++)
      if (validBit(p.valid, j, i)) { s.valid |= (uint8_t)(1u << i); n.seenMask |= (uint8_t)(1u << i); }
    s.reset = j == 0 ? p.reset : 0;
    s.gapBefore = j == 0 ? gap : 0;
    s.tHubUs = n.clock.toHub(p.t_us + j * SAMPLE_PERIOD_US);
    memcpy(s.raw, p.raw[j], sizeof(s.raw));
    if (xQueueSend(n.q, &s, 0) != pdTRUE) {   // sensor task behind: keep the newest
      Sample old;
      xQueueReceive(n.q, &old, 0);
      xQueueSend(n.q, &s, 0);
      n.queueDrop++;
    }
  }
}

static bool connectNode(uint8_t k) {
  NodeRt& n = s_n[k];
  if (!n.client) {
    n.client = NimBLEDevice::createClient();
    s_clientCb[k].k = k;
    n.client->setClientCallbacks(&s_clientCb[k], false);
    n.client->setConnectionParams(NODE_CONN_MIN_INT, NODE_CONN_MAX_INT, 0, NODE_SUPERVISION_TO);
    n.client->setConnectTimeout(3000);
  }
  if (!n.client->connect(n.addr, true, false, true)) return false;
  NimBLERemoteService* svc = n.client->getService(SVC_UUID);
  NimBLERemoteCharacteristic* ch = svc ? svc->getCharacteristic(SIGNOVA_NODE_DATA_UUID) : nullptr;
  n.seq.reset();
  n.clock.reset();   // the node may have rebooted (new micros() origin)
  n.seenMask = 0;
  if (!ch || !ch->canNotify() ||
      !ch->subscribe(true, [k](NimBLERemoteCharacteristic*, uint8_t* d, size_t len, bool) { onData(k, d, len); })) {
    Serial.printf("[NODE] %s: layanan data tidak ditemukan, putus\n", NODE_NAME[k]);
    n.client->disconnect();
    return false;
  }
  n.mtu = n.client->getMTU();
  n.handle = n.client->getConnHandle();
  n.mac = n.addr.toString();
  n.connected = true;
  n.connects++;
  if (n.mtu < NODE_MIN_MTU) Serial.printf("[NODE] %s: MTU %u terlalu kecil (perlu %u)\n", NODE_NAME[k], n.mtu.load(), NODE_MIN_MTU);
  return true;
}

static void nodeTask(void*) {
  NimBLEScan* scan = NimBLEDevice::getScan();
  bool wasConn[N_NODES] = {false, false};
  for (;;) {
    bool missing = false;
    for (uint8_t k = 0; k < N_NODES; k++) {
      NodeRt& n = s_n[k];
      if (n.connected != wasConn[k]) {
        wasConn[k] = n.connected;
        if (n.connected) Serial.printf("[NODE] %s tersambung (%s, MTU %u, handle %u)\n", NODE_NAME[k], n.mac.c_str(), n.mtu.load(), n.handle.load());
        else Serial.printf("[NODE] %s TERPUTUS, mencari lagi\n", NODE_NAME[k]);
      }
      if (n.connected) continue;
      missing = true;
      if (n.found) {
        if (scan->isScanning()) scan->stop();   // connect while scanning is refused by the controller
        if (!connectNode(k)) {
          n.found = false;
          Serial.printf("[NODE] %s: gagal menyambung, coba lagi\n", NODE_NAME[k]);
        }
        wasConn[k] = n.connected;
        if (n.connected) Serial.printf("[NODE] %s tersambung (%s, MTU %u, handle %u)\n", NODE_NAME[k], n.mac.c_str(), n.mtu.load(), n.handle.load());
      }
    }
    if (missing && !scan->isScanning()) scan->start(0, false, true);   // 0 = until stopped
    if (!missing && scan->isScanning()) scan->stop();
    vTaskDelay(pdMS_TO_TICKS(100));
  }
}

void begin() {
  for (auto& n : s_n) n.q = xQueueCreate(NODE_QUEUE_LEN, sizeof(Sample));
  NimBLEScan* scan = NimBLEDevice::getScan();
  scan->setScanCallbacks(&s_scanCb, false);
  scan->setActiveScan(true);   // node name is in the scan response
  scan->setInterval(100);
  scan->setWindow(50);         // leave radio time for the phone connection
  scan->setMaxResults(0);      // callbacks only
  xTaskCreate(nodeTask, "nodes", 4096, nullptr, 2, nullptr);
}

bool pop(uint8_t k, Sample& s) { return s_n[k].q && xQueueReceive(s_n[k].q, &s, 0) == pdTRUE; }
bool connected(uint8_t k) { return s_n[k].connected; }
bool sensorSeen(uint8_t k, uint8_t s) { return s_n[k].connected && (s_n[k].seenMask >> s & 1u); }

void printStatus(Print& out) {
  uint32_t now = millis();
  for (uint8_t k = 0; k < N_NODES; k++) {
    NodeRt& n = s_n[k];
    out.printf("[NODE] %s: %s", NODE_NAME[k], n.connected ? "tersambung" : "TIDAK tersambung");
    if (n.connected)
      out.printf(" %s MTU %u, sensor 0x68 %s 0x69 %s, paket terakhir %lu ms lalu", n.mac.c_str(), n.mtu.load(),
                 (n.seenMask & 1) ? "ok" : "-", (n.seenMask & 2) ? "ok" : "-", (unsigned long)(now - n.lastPktMs));
    out.printf("\n       paket %lu, sampel hilang %lu, antrean penuh %lu, paket rusak %lu, sensor di-reset node %lu, sambung %lu x\n",
               (unsigned long)n.packets, (unsigned long)n.lost, (unsigned long)n.queueDrop, (unsigned long)n.badPkts,
               (unsigned long)n.resets, (unsigned long)n.connects);
  }
}

}  // namespace nodes
#endif
