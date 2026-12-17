#pragma once
#include <Arduino.h>
#include "ui_types.h"

// OLED 1.3" 128x64 (U8g2). Dipanggil HANYA dari loop() (pemilik tunggal I2C OLED).
namespace display {
bool begin();                                     // false jika OLED tidak terdeteksi di 0x3C (firmware tetap berjalan tanpa layar)
void render(const UiSnapshot& s, uint32_t nowMs); // menggambar ke buffer; I2C hanya dikirim jika isi layar berubah
}
