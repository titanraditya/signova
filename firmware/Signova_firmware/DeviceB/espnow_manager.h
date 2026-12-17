#pragma once
#include <Arduino.h>
#include "protocol.h"

namespace espnow {
struct RxItem {
  uint32_t rx_us;                       // micros() saat callback
  int8_t   rssi;
  uint8_t  len;
  uint8_t  data[ESPNOW_MAX_PAYLOAD];
};

bool begin();                                          // WiFi STA + channel tetap + esp_now_init + peer A
bool popRx(RxItem& it, TickType_t wait);               // dari GatewayTask
bool send(const void* data, size_t len);               // HANYA dari GatewayTask (pemilik tunggal TX)

uint32_t txCbOk();
uint32_t txCbFail();
uint32_t txCallFail();
uint32_t rxTotal();                                     // SEMUA callback terima (sebelum filter MAC/format)
void applyCoexPreference();                            // panggil SETELAH BLE diinisialisasi
void logRadioInfo();                                   // channel, mode power-save Wi-Fi, preferensi koeksistensi
uint32_t rxQueueDrop();                                // queue penuh (Gateway terlalu lambat)
uint32_t rxBadMac();
uint32_t rxBadFmt();
}
