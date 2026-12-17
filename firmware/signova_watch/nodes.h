#pragma once
// Hub side of the left glove built from three ESP32-C3: BLE central to node A and node B (node_proto.h).
// A low-priority task scans / connects / subscribes; notifications are split into 100 Hz samples and queued
// per node for the sensor task (imu.cpp), which runs the fusion of all six sensors.
#include <Arduino.h>
#include "config.h"
#include "node_proto.h"

#if IS_3ESP && !IS_NODE
namespace nodes {

struct Sample {
  uint8_t valid;          // bit s = sensor s (0x68 / 0x69) read OK
  uint8_t reset;          // bit s = sensor s re-initialised by the node just before this sample
  uint16_t gapBefore;     // samples lost before this one (BLE / queue)
  uint32_t tHubUs;        // sample time on the hub's micros() clock (nproto::ClockMap)
  int16_t raw[nproto::N_PER_NODE][6];
};

void begin();                                   // after ble::begin() (NimBLEDevice initialised)
bool pop(uint8_t node, Sample& s);              // sensor task
bool connected(uint8_t node);
bool sensorSeen(uint8_t node, uint8_t s);       // a valid sample of that sensor arrived since connecting
void printStatus(Print& out);

}  // namespace nodes
#endif
