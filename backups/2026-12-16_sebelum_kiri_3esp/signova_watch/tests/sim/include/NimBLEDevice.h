#pragma once
// PC stand-in for the NimBLE-Arduino 2.x API subset used by ble_link.cpp.
// The test harness plays the phone: it calls the registered callbacks and reads notifications.
#include "Arduino.h"
#include <map>
#include <vector>
#include <string>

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

class NimBLEDevice {
 public:
  static bool init(const std::string&) { return true; }
  static bool setMTU(uint16_t) { return true; }
  static bool setPower(int8_t) { return true; }
  static NimBLEServer* createServer();
  static NimBLEAdvertising* getAdvertising();
};

// harness access
namespace simble {
NimBLEServer* server();
NimBLECharacteristic* characteristic(const std::string& uuid);
}
