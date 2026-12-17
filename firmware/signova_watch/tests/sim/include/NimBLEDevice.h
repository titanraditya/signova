#pragma once
// PC stand-in for the NimBLE-Arduino 2.x API subset used by ble_link.cpp.
// The test harness plays the phone: it calls the registered callbacks and reads notifications.
#include "Arduino.h"
#include <map>
#include <vector>
#include <string>
#include <functional>
#include <atomic>
#include <mutex>

class NimBLEServer;
class NimBLECharacteristic;

namespace NIMBLE_PROPERTY { enum : uint32_t { READ = 2, WRITE = 8, NOTIFY = 16 }; }

class NimBLEConnInfo {
 public:
  uint16_t handle = 1, mtu = 23;
  uint16_t getConnHandle() const { return handle; }
  uint16_t getMTU() const { return mtu; }
};

class NimBLEAttValue {
 public:
  std::vector<uint8_t> v;
  size_t size() const { return v.size(); }
  const uint8_t* data() const { return v.data(); }
};

class NimBLEServerCallbacks {
 public:
  virtual ~NimBLEServerCallbacks() {}
  virtual void onConnect(NimBLEServer*, NimBLEConnInfo&) {}
  virtual void onDisconnect(NimBLEServer*, NimBLEConnInfo&, int) {}
  virtual void onMTUChange(uint16_t, NimBLEConnInfo&) {}
};

class NimBLECharacteristicCallbacks {
 public:
  virtual ~NimBLECharacteristicCallbacks() {}
  virtual void onWrite(NimBLECharacteristic*, NimBLEConnInfo&) {}
  virtual void onSubscribe(NimBLECharacteristic*, NimBLEConnInfo&, uint16_t) {}
};

class NimBLECharacteristic {
 public:
  std::string uuid;
  uint32_t props = 0;
  NimBLECharacteristicCallbacks* cb = nullptr;
  NimBLEAttValue value;
  void setCallbacks(NimBLECharacteristicCallbacks* c) { cb = c; }
  NimBLEAttValue getValue() const { return value; }
  bool notify(const uint8_t* d, size_t n, uint16_t = 0xFFFF) const;   // -> harness (sim_world.cpp)
};

class NimBLEService {
 public:
  NimBLECharacteristic* createCharacteristic(const char* uuid, uint32_t props);
};

class NimBLEServer {
 public:
  NimBLEServerCallbacks* cb = nullptr;
  void setCallbacks(NimBLEServerCallbacks* c, bool = true) { cb = c; }
  void advertiseOnDisconnect(bool) {}
  NimBLEService* createService(const char*) { return &_svc; }
  void updateConnParams(uint16_t, uint16_t, uint16_t, uint16_t, uint16_t) const {}
 private:
  NimBLEService _svc;
};

class NimBLEAdvertisementData {
 public:
  std::string name;
  bool setName(const std::string& n, bool = true) { name = n; return true; }
};

class NimBLEAdvertising {
 public:
  bool setScanResponseData(const NimBLEAdvertisementData& d) { name = d.name; return true; }
  bool addServiceUUID(const char*) { return true; }
  bool setName(const std::string& n) { name = n; return true; }
  void enableScanResponse(bool) {}
  bool start(uint32_t = 0) { started = true; return true; }
  bool stop() { started = false; return true; }
  std::string name;
  bool started = false;
};

// ---- central role (left 3 ESP hub): scan + client. The harness plays the nodes.
class NimBLEUUID {
 public:
  std::string s;
  NimBLEUUID(const char* u = "") : s(u) {}
  bool operator==(const NimBLEUUID& o) const { return s == o.s; }
};

class NimBLEAddress {
 public:
  std::string s;
  NimBLEAddress() {}
  NimBLEAddress(const std::string& a, uint8_t = 0) : s(a) {}
  std::string toString() const { return s; }
  bool operator==(const NimBLEAddress& o) const { return s == o.s; }
};

class NimBLEAdvertisedDevice {
 public:
  std::string name, svc;
  NimBLEAddress addr;
  bool isAdvertisingService(const NimBLEUUID& u) const { return svc == u.s; }
  std::string getName() const { return name; }
  const NimBLEAddress& getAddress() const { return addr; }
};

class NimBLEScanCallbacks {
 public:
  virtual ~NimBLEScanCallbacks() {}
  virtual void onResult(const NimBLEAdvertisedDevice*) {}
};

class NimBLEScan {
 public:
  NimBLEScanCallbacks* cb = nullptr;
  std::atomic<bool> scanning{false};
  std::atomic<int> starts{0};
  void setScanCallbacks(NimBLEScanCallbacks* c, bool = false) { cb = c; }
  void setActiveScan(bool) {}
  void setInterval(uint16_t) {}
  void setWindow(uint16_t) {}
  void setMaxResults(uint8_t) {}
  bool start(uint32_t, bool = false, bool = true) { scanning = true; starts++; return true; }
  bool stop() { scanning = false; return true; }
  bool isScanning() { return scanning; }
};

class NimBLERemoteCharacteristic {
 public:
  typedef std::function<void(NimBLERemoteCharacteristic*, uint8_t*, size_t, bool)> notify_callback;
  notify_callback cb;
  std::mutex m;
  bool canNotify() const { return true; }
  bool subscribe(bool, const notify_callback c = nullptr, bool = true) { std::lock_guard<std::mutex> g(m); cb = c; return true; }
};

class NimBLERemoteService {
 public:
  NimBLERemoteCharacteristic chr;
  NimBLERemoteCharacteristic* getCharacteristic(const char*) { return &chr; }
};

class NimBLEClient;
class NimBLEClientCallbacks {
 public:
  virtual ~NimBLEClientCallbacks() {}
  virtual void onDisconnect(NimBLEClient*, int) {}
};

namespace simble { bool clientConnect(NimBLEClient* c, const NimBLEAddress& a); }   // harness decides

class NimBLEClient {
 public:
  NimBLEClientCallbacks* cb = nullptr;
  NimBLERemoteService svc;
  NimBLEAddress peer;
  std::atomic<bool> conn{false};
  void setClientCallbacks(NimBLEClientCallbacks* c, bool = true) { cb = c; }
  void setConnectionParams(uint16_t, uint16_t, uint16_t, uint16_t, uint16_t = 16, uint16_t = 16) {}
  void setConnectTimeout(uint32_t) {}
  bool connect(const NimBLEAddress& a, bool = true, bool = false, bool = true) {
    peer = a;
    conn = simble::clientConnect(this, a);
    return conn;
  }
  NimBLERemoteService* getService(const NimBLEUUID&) { return conn ? &svc : nullptr; }
  bool disconnect(uint8_t = 0x13) { if (conn) { conn = false; if (cb) cb->onDisconnect(this, 0x16); } return true; }
  uint16_t getMTU() const { return 247; }
  uint16_t getConnHandle() const { return 5; }
};

class NimBLEDevice {
 public:
  static bool init(const std::string&) { return true; }
  static bool setMTU(uint16_t) { return true; }
  static bool setPower(int8_t) { return true; }
  static NimBLEServer* createServer();
  static NimBLEAdvertising* getAdvertising();
  static NimBLEScan* getScan();
  static NimBLEClient* createClient();
  static NimBLEAddress getAddress() { return NimBLEAddress("aa:bb:cc:00:00:01"); }
};

// harness access
namespace simble {
NimBLEServer* server();
NimBLECharacteristic* characteristic(const std::string& uuid);
}
