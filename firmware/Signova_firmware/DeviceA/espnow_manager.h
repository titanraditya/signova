#pragma once
#include <Arduino.h>
#include "protocol.h"

// Lapisan tipis di atas esp_now.h (IDF 5.x). Device A hanya punya satu peer: Device B.
namespace espnow {
struct RxMsg { uint8_t len; uint8_t data[32]; };   // hanya perintah B -> A (kecil)

bool begin();                                  // WiFi STA + channel tetap + esp_now_init + peer B
bool send(const void* data, size_t len);       // non-blocking; hanya dipanggil dari loop()
bool popRx(RxMsg& m);                          // non-blocking; ambil perintah dari B
uint32_t lastRxMs();                           // millis() paket sah terakhir dari B (0 = belum pernah)

uint32_t txFailTotal();                        // kegagalan call + kegagalan callback (setelah retry MAC)
uint32_t txCbOk();
uint32_t txCbFail();
uint32_t txCallFail();
uint32_t rxDropped();                          // antrean perintah penuh
uint32_t rxBadMac();
uint32_t rxBadFmt();
}
