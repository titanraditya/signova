# Catatan teknisi — jam kanan Signova (2026-12-14)

## Masalah
Sensor **MPU6050 jempol tidak terdeteksi**. Lima sensor lain normal.

| Sensor     | Channel TCA9548A | Status |
|------------|------------------|--------|
| palm (punggung tangan) | ch2 | OK |
| **jempol** | **ch7 (SD7/SC7)** | **TIDAK ADA** |
| telunjuk   | ch6 | OK |
| tengah     | ch5 | OK |
| manis      | ch4 | OK |
| kelingking | ch3 | OK |

Bukti:
- Log boot: `thumb TCA ch7: TIDAK ADA (WHO_AM_I 0x00)`.
- Scan I2C channel 7: tidak ada perangkat di 0x68 maupun 0x69. 0x3C = OLED di bus utama, wajar muncul di semua channel.
- LED modul MPU jempol **menyala**, jadi VCC/GND sampai ke modul.

## Dugaan
Jalur data putus: kabel **SDA** (SD7 → SDA MPU) atau **SCL** (SC7 → SCL MPU), atau solderan lepas.
Kabel jempol paling sering tertekuk, jadi cek dulu bagian di sendi jempol. Kalau kabel dan solderan
baik, berarti modul MPU-nya rusak; ganti dengan MPU6050 baru, AD0 ke GND (alamat 0x68).

Langkah cek:
1. Multimeter mode kontinuitas: SD7 ↔ SDA MPU jempol, SC7 ↔ SCL MPU jempol.
2. Pastikan tidak ada hubung singkat SDA/SCL ke GND/VCC.
3. Periksa solderan di kedua ujung.

## Setelah diperbaiki
- **Tidak perlu flash ulang.** Firmware mencoba menyambung ulang sensor setiap 200 ms.
- Cek lewat USB (serial 115200): ketik `c`. Baris `ch7:` harus berisi `0x68`. Ketik `i` → `sensor ok 0x3F` (semua 6).
- Jika modul diganti: posisi & arah pasang sama seperti sebelumnya (sumbu X ke ujung jari, Z keluar dari punggung jari),
  lalu kalibrasi accelerometer ulang (`tools/watch_check_gui.py --accel`).

## Jangan diubah
Urutan channel lain, pin tombol/OLED/DFPlayer (D4/D5 = I2C ke OLED dan TCA; D6/D7 = DFPlayer),
dan saklar baterai (DFPlayer mengambil daya dari baterai lewat saklar).
