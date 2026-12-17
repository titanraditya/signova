#pragma once
// BLE peripheral (NimBLE-Arduino 2.x). Callbacks only copy into queues; main loop does the work.
#include <Arduino.h>
#include "protocol.h"

namespace ble {

struct Command {
  uint8_t len;
  uint8_t data[200];
};

void begin(const char* name);
bool connected();
uint16_t mtu();
bool frameSubscribed();
bool eventSubscribed();
bool popCommand(Command& c);
bool popConnChange(bool& nowConnected);       // edge events for the main loop

bool sendFrame(const proto::FramePkt& p);     // false = not delivered (counted in notifyFail)
void sendEvent(uint8_t type, uint8_t seq, const void* payload, size_t n);
uint32_t notifyFail();

}  // namespace ble
