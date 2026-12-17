#pragma once
#include <Arduino.h>
#include "app_protocol.h"

// Lapisan transport BLE (NimBLE-Arduino 2.x). SELURUH ketergantungan library BLE ada di ble_link.cpp:
// jika versi library berbeda, hanya file itu yang perlu disesuaikan.
// Callback BLE hanya menyalin ke queue; tidak ada pemrosesan di callback.
namespace ble {

struct CmdMsg { uint8_t len; uint8_t data[200]; uint64_t rx_us; };   // satu write dari aplikasi + esp_timer_get_time() saat diterima
enum ConnEvType : uint8_t { CE_CONNECTED = 1, CE_DISCONNECTED = 2, CE_MTU = 3, CE_SUBS = 4 };
struct ConnEv { uint8_t type; bool evt, sensor, audio; uint16_t mtu; };

bool begin();                       // init NimBLE, GATT, mulai advertising
void startAdvertising();            // aman dipanggil berulang
bool connected();
uint16_t mtu();                     // 0 jika tidak terhubung

// Return true jika stack menerima notifikasi (false: macet / tidak subscribe / MTU kurang).
bool notifyEvent(const uint8_t* d, size_t n);
bool notifySensor(const uint8_t* d, size_t n);
bool notifyAudio(const uint8_t* d, size_t n);

bool popCommand(CmdMsg& m);         // non-blocking
bool popConnEv(ConnEv& e);          // non-blocking

bool evtSubscribed();
bool sensorSubscribed();
bool audioSubscribed();
uint32_t badWrites();               // write ditolak (terlalu pendek/panjang)
uint32_t cmdDropped();              // queue perintah penuh
}
