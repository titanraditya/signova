#include "ble_link.h"
#include <NimBLEDevice.h>
#include "config.h"
#include <atomic>

namespace ble {

static NimBLEServer* s_server = nullptr;
static NimBLECharacteristic *s_cmd = nullptr, *s_frame = nullptr, *s_event = nullptr;
static QueueHandle_t s_cmdQ = nullptr, s_connQ = nullptr;
static std::atomic<bool> s_connected{false}, s_frameSub{false}, s_eventSub{false};
static std::atomic<uint16_t> s_mtu{23};
static std::atomic<uint32_t> s_notifyFail{0};

class ServerCb : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer* srv, NimBLEConnInfo& info) override {
    s_mtu = info.getMTU();
    s_connected = true;
    srv->updateConnParams(info.getConnHandle(), BLE_CONN_MIN_INT, BLE_CONN_MAX_INT, 0, 400);
    bool c = true;
    xQueueSend(s_connQ, &c, 0);
  }
  void onDisconnect(NimBLEServer*, NimBLEConnInfo&, int) override {
    s_connected = false;
    s_frameSub = false;
    s_eventSub = false;
    s_mtu = 23;
    bool c = false;
    xQueueSend(s_connQ, &c, 0);
    // advertising restarts automatically (advertiseOnDisconnect)
  }
  void onMTUChange(uint16_t mtu, NimBLEConnInfo&) override { s_mtu = mtu; }
};

class CmdCb : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic* c, NimBLEConnInfo&) override {
    NimBLEAttValue v = c->getValue();
    Command cmd;
    if (v.size() < 2 || v.size() > sizeof(cmd.data)) return;
    cmd.len = (uint8_t)v.size();
    memcpy(cmd.data, v.data(), v.size());
    xQueueSend(s_cmdQ, &cmd, 0);
  }
};

class SubCb : public NimBLECharacteristicCallbacks {
  void onSubscribe(NimBLECharacteristic* c, NimBLEConnInfo&, uint16_t subValue) override {
    bool on = (subValue & 0x0001) != 0;   // notifications
    if (c == s_frame) s_frameSub = on;
    else if (c == s_event) s_eventSub = on;
  }
};

static ServerCb s_serverCb;
static CmdCb s_cmdCb;
static SubCb s_subCb;

void begin(const char* name) {
  s_cmdQ = xQueueCreate(8, sizeof(Command));
  s_connQ = xQueueCreate(4, sizeof(bool));
  NimBLEDevice::init(name);
  NimBLEDevice::setMTU(BLE_MTU);
  NimBLEDevice::setPower(6);   // dBm
  s_server = NimBLEDevice::createServer();
  s_server->setCallbacks(&s_serverCb, false);
  s_server->advertiseOnDisconnect(true);
  NimBLEService* svc = s_server->createService(SIGNOVA_SVC_UUID);
  s_cmd = svc->createCharacteristic(SIGNOVA_CMD_UUID, NIMBLE_PROPERTY::WRITE);
  s_cmd->setCallbacks(&s_cmdCb);
  s_frame = svc->createCharacteristic(SIGNOVA_FRAME_UUID, NIMBLE_PROPERTY::NOTIFY);
  s_frame->setCallbacks(&s_subCb);
  s_event = svc->createCharacteristic(SIGNOVA_EVENT_UUID, NIMBLE_PROPERTY::NOTIFY);
  s_event->setCallbacks(&s_subCb);
  // Advertising packet (31 B max): flags 3 B + 128-bit service UUID 18 B. The name ("Signova-R", 11 B) does not fit
  // as well (found on the real watch 2026-12-14: name missing), so it goes into the scan response.
  NimBLEAdvertising* adv = NimBLEDevice::getAdvertising();
  adv->addServiceUUID(SIGNOVA_SVC_UUID);
  NimBLEAdvertisementData scan;
  scan.setName(name);
  adv->setScanResponseData(scan);
  adv->enableScanResponse(true);
  adv->start();
}

bool connected() { return s_connected; }
uint16_t mtu() { return s_mtu; }
bool frameSubscribed() { return s_frameSub; }
bool eventSubscribed() { return s_eventSub; }
bool popCommand(Command& c) { return xQueueReceive(s_cmdQ, &c, 0) == pdTRUE; }
bool popConnChange(bool& now) { return xQueueReceive(s_connQ, &now, 0) == pdTRUE; }

bool sendFrame(const proto::FramePkt& p) {
  if (!s_connected || !s_frameSub) return false;
  bool ok = s_frame->notify(reinterpret_cast<const uint8_t*>(&p), sizeof(p));
  if (!ok) s_notifyFail++;
  return ok;
}

void sendEvent(uint8_t type, uint8_t seq, const void* payload, size_t n) {
  if (!s_connected || !s_eventSub) return;
  if (2 + n + proto::ATT_OVERHEAD > s_mtu) { s_notifyFail++; return; }   // would be truncated: MTU not raised yet
  uint8_t buf[2 + 64];
  if (n > sizeof(buf) - 2) n = sizeof(buf) - 2;
  buf[0] = type;
  buf[1] = seq;
  if (n) memcpy(buf + 2, payload, n);
  if (!s_event->notify(buf, 2 + n)) s_notifyFail++;
}

uint32_t notifyFail() { return s_notifyFail; }

}  // namespace ble
