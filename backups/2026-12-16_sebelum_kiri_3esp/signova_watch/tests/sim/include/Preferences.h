#pragma once
// PC stand-in for the ESP32 Preferences (NVS) library: in-memory, per process.
#include "Arduino.h"
#include <map>
#include <string>
#include <vector>

class Preferences {
 public:
  bool begin(const char* ns, bool readOnly = false, const char* = nullptr) {
    _ns = ns; _ro = readOnly;
    return !readOnly || store().count(_ns);
  }
  void end() {}
  size_t putBytes(const char* k, const void* v, size_t n) {
    if (_ro) return 0;
    auto p = (const uint8_t*)v;
    store()[_ns][k] = std::vector<uint8_t>(p, p + n);
    return n;
  }
  size_t getBytesLength(const char* k) { auto& m = store()[_ns]; return m.count(k) ? m[k].size() : 0; }
  size_t getBytes(const char* k, void* buf, size_t maxLen) {
    auto& m = store()[_ns];
    if (!m.count(k) || m[k].size() > maxLen) return 0;
    memcpy(buf, m[k].data(), m[k].size());
    return m[k].size();
  }
  bool remove(const char* k) { return store()[_ns].erase(k) > 0; }

 private:
  static std::map<std::string, std::map<std::string, std::vector<uint8_t>>>& store() {
    static std::map<std::string, std::map<std::string, std::vector<uint8_t>>> s;
    return s;
  }
  std::string _ns;
  bool _ro = false;
};
