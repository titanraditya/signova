#include "ble_link.h"
#include "config.h"
#include <NimBLEDevice.h>
#include <esp_timer.h>
#include <atomic>

// Memakai NimBLE-Arduino seri 2.x. Panggilan library yang dipakai (jika kompilasi gagal, cek nama/signature ini):
//  NimBLEDevice::init(name), ::setMTU(n), ::createServer(), ::getAdvertising()
//  NimBLEServer::setCallbacks(), ::createService(uuid), ::updateConnParams(handle,min,max,lat,timeout)
//  NimBLEServerCallbacks: onConnect(NimBLEServer*, NimBLEConnInfo&), onDisconnect(..., int reason), onMTUChange(uint16_t, NimBLEConnInfo&)
//  NimBLEService::createCharacteristic(uuid, props), ::start()
//  NimBLECharacteristicCallbacks: onWrite(NimBLECharacteristic*, NimBLEConnInfo&), onSubscribe(NimBLECharacteristic*, NimBLEConnInfo&, uint16_t)
//  NimBLECharacteristic::getValue() -> NimBLEAttValue (.data(), .size()), ::notify(const uint8_t*, size_t, uint16_t connHandle)
//  NimBLEAdvertising::setName(), ::addServiceUUID(), ::enableScanResponse(bool), ::setMinInterval(), ::setMaxInterval(), ::start(), ::isAdvertising()
//  NimBLEConnInfo::getConnHandle()

namespace ble {

static constexpr uint16_t NO_CONN = 0xFFFF;
enum Which : uint8_t { W_EVT = 0, W_SENSOR = 1, W_AUDIO = 2 };

static NimBLECharacteristic *s_chCmd = nullptr, *s_chEvt = nullptr, *s_chSensor = nullptr, *s_chAudio = nullptr;
static QueueHandle_t s_cmdQ = nullptr, s_connQ = nullptr;
static std::atomic<uint16_t> s_conn{NO_CONN}, s_mtu{0};
static std::atomic<bool> s_connected{false}, s_sub[3] = {{false}, {false}, {false}};
static std::atomic<uint32_t> s_badWrites{0}, s_cmdDrop{0};

static void pushConn(uint8_t type) {
  ConnEv e = {};
  e.type = type; e.mtu = s_mtu.load();
  e.evt = s_sub[W_EVT].load(); e.sensor = s_sub[W_SENSOR].load(); e.audio = s_sub[W_AUDIO].load();
  xQueueSend(s_connQ, &e, 0);
}

class ServerCb : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer* srv, NimBLEConnInfo& info) override {
    s_conn.store(info.getConnHandle());
    s_connected.store(true);
    s_mtu.store(23);                                           // default ATT sampai dinegosiasi
    for (auto& s : s_sub) s.store(false);
    srv->updateConnParams(info.getConnHandle(), BLE_CONN_MIN_INT, BLE_CONN_MAX_INT, BLE_CONN_LATENCY, BLE_CONN_TIMEOUT);
    pushConn(CE_CONNECTED);
  }
  void onDisconnect(NimBLEServer*, NimBLEConnInfo&, int) override {
    s_connected.store(false);
    s_conn.store(NO_CONN);
    s_mtu.store(0);
    for (auto& s : s_sub) s.store(false);
    pushConn(CE_DISCONNECTED);
  }
  void onMTUChange(uint16_t mtu, NimBLEConnInfo&) override {
    s_mtu.store(mtu);
    pushConn(CE_MTU);
  }
};

class CmdCb : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* c, NimBLEConnInfo&) override {
    NimBLEAttValue v = c->getValue();
    size_t n = v.size();
    if (n < 2 || n > sizeof(CmdMsg::data)) { s_badWrites++; return; }
    static CmdMsg m;                                           // callback serial di satu task host
    m.len = (uint8_t)n;
    m.rx_us = (uint64_t)esp_timer_get_time();                  // dipakai ACMD_SET_TIME agar tidak terkena jeda antrean task
    memcpy(m.data, v.data(), n);
    if (xQueueSend(s_cmdQ, &m, 0) != pdTRUE) s_cmdDrop++;
  }
};

class SubCb : public NimBLECharacteristicCallbacks {
 public:
  explicit SubCb(uint8_t w) : _w(w) {}
  void onSubscribe(NimBLECharacteristic*, NimBLEConnInfo&, uint16_t subValue) override {
    s_sub[_w].store((subValue & 0x01) != 0);                   // bit0 = notify
    pushConn(CE_SUBS);
  }
 private:
  uint8_t _w;
};

static ServerCb s_serverCb;
static CmdCb s_cmdCb;
static SubCb s_subEvt(W_EVT), s_subSensor(W_SENSOR), s_subAudio(W_AUDIO);

bool begin() {
  s_cmdQ = xQueueCreate(8, sizeof(CmdMsg));
  s_connQ = xQueueCreate(8, sizeof(ConnEv));
  if (!s_cmdQ || !s_connQ) { Serial.println("[BLE] ERROR: gagal membuat queue"); return false; }

  NimBLEDevice::init(BLE_DEVICE_NAME);
  NimBLEDevice::setMTU(BLE_PREFERRED_MTU);
  NimBLEServer* server = NimBLEDevice::createServer();
  server->setCallbacks(&s_serverCb);
  NimBLEService* svc = server->createService(SIGNOVA_UUID_SERVICE);

  s_chCmd = svc->createCharacteristic(SIGNOVA_UUID_COMMAND, NIMBLE_PROPERTY::WRITE);
  s_chCmd->setCallbacks(&s_cmdCb);
  s_chEvt = svc->createCharacteristic(SIGNOVA_UUID_EVENT, NIMBLE_PROPERTY::NOTIFY);
  s_chEvt->setCallbacks(&s_subEvt);
  s_chSensor = svc->createCharacteristic(SIGNOVA_UUID_SENSOR, NIMBLE_PROPERTY::NOTIFY);
  s_chSensor->setCallbacks(&s_subSensor);
  s_chAudio = svc->createCharacteristic(SIGNOVA_UUID_AUDIO, NIMBLE_PROPERTY::NOTIFY);
  s_chAudio->setCallbacks(&s_subAudio);
  svc->start();

  NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
  adv->setName(BLE_DEVICE_NAME);
  adv->addServiceUUID(SIGNOVA_UUID_SERVICE);
  adv->enableScanResponse(true);
  adv->setMinInterval(BLE_ADV_MIN_INT);                       // iklan lebih jarang = lebih sedikit rebutan radio dengan ESP-NOW
  adv->setMaxInterval(BLE_ADV_MAX_INT);
  bool ok = adv->start();
  Serial.printf("[BLE] siap, advertising %s sebagai \"%s\"\n", ok ? "aktif" : "GAGAL", BLE_DEVICE_NAME);
  return ok;
}

void startAdvertising() {
  NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
  if (!adv->isAdvertising()) adv->start();
}

bool connected() { return s_connected.load(); }
uint16_t mtu() { return s_mtu.load(); }

static bool notifyOn(NimBLECharacteristic* c, uint8_t which, const uint8_t* d, size_t n) {
  if (!c || !s_connected.load() || !s_sub[which].load()) return false;
  uint16_t m = s_mtu.load();
  if (m < 3 || n + 3 > m) return false;                        // payload notifikasi maks = MTU - 3
  return c->notify(d, n, s_conn.load());
}
bool notifyEvent(const uint8_t* d, size_t n)  { return notifyOn(s_chEvt, W_EVT, d, n); }
bool notifySensor(const uint8_t* d, size_t n) { return notifyOn(s_chSensor, W_SENSOR, d, n); }
bool notifyAudio(const uint8_t* d, size_t n)  { return notifyOn(s_chAudio, W_AUDIO, d, n); }

bool popCommand(CmdMsg& m) { return s_cmdQ && xQueueReceive(s_cmdQ, &m, 0) == pdTRUE; }
bool popConnEv(ConnEv& e)  { return s_connQ && xQueueReceive(s_connQ, &e, 0) == pdTRUE; }
bool evtSubscribed()    { return s_sub[W_EVT].load(); }
bool sensorSubscribed() { return s_sub[W_SENSOR].load(); }
bool audioSubscribed()  { return s_sub[W_AUDIO].load(); }
uint32_t badWrites()    { return s_badWrites.load(); }
uint32_t cmdDropped()   { return s_cmdDrop.load(); }

}  // namespace ble
