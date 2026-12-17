# Signova – Panduan Firmware (Device A + Device B)

## 1. Persiapan Arduino IDE

| Item | Nilai |
|---|---|
| Board | XIAO_ESP32S3 (paket Arduino-ESP32 **3.1.1**) |
| USB CDC On Boot | **Enabled** (kedua board; Serial B tidak boleh berebut UART0 dengan DFPlayer) |
| PSRAM | OPI PSRAM (Device B) |
| Library tambahan (Device B) | **NimBLE-Arduino seri 2.x**, **U8g2** |
| Library tambahan (Device A) | tidak ada |

Struktur folder: `DeviceA/` dan `DeviceB/`, masing-masing berisi `.ino` dengan nama yang sama dengan foldernya. `protocol.h` ada di kedua folder dan **harus identik**.

Konfigurasi yang perlu Anda sesuaikan: `DeviceB/config.h` → `OLED_CONTROLLER_SH1106` atau `OLED_CONTROLLER_SSD1306` (gejala salah driver: layar bergeser 2 piksel atau acak); `MIC_GAIN_SHIFT` (penguatan 2ⁿ, mulai 3); `DFP_USE_BUSY_PIN`.

## 2. Pin

**Device A**

| Fungsi | XIAO | GPIO |
|---|---|---|
| I2C SDA ke TCA9548A | D4 | 5 |
| I2C SCL ke TCA9548A | D5 | 6 |
| RESET TCA9548A | D3 | 4 |
| Sensor jari 1..5 (jempol..kelingking) | TCA channel 2..6 | – |

**Device B**

| Fungsi | XIAO | GPIO | Tujuan |
|---|---|---|---|
| Button 1 | D0 | 1 | ke GND (INPUT_PULLUP) |
| Button 2 | D1 | 2 | ke GND (INPUT_PULLUP) |
| (kosong) | D2 | 3 | strapping, jangan dipakai |
| DFPlayer BUSY | D3 | 4 | BUSY (LOW = memutar) |
| OLED SDA | D4 | 5 | SDA |
| OLED SCL | D5 | 6 | SCL |
| DFPlayer RX | D6 | 43 | TX ESP32 lewat resistor 1 kΩ |
| DFPlayer TX | D7 | 44 | RX ESP32 |
| INMP441 SCK | D8 | 7 | SCK |
| INMP441 WS | D9 | 8 | WS |
| INMP441 SD | D10 | 9 | SD |
| INMP441 L/R | – | – | GND (kanal kiri) |
| TCA9548A (sensor lokal) SDA/SCL | D4/D5 | 5/6 | **berbagi bus dengan OLED**; alamat TCA 0x70 (A0-A2 ke GND) |
| TCA9548A RESET | – | – | tidak dihubungkan (D2/GPIO3 adalah strapping pin); `PIN_TCA_RESET = -1` |
| MPU6050 jari 1..5 | – | – | channel TCA sesuai `FINGER_TCA_CH` di `config.h` (default 0..4; jalankan Serial `c` untuk memindai). AD0 ke GND |

Catatan daya: DFPlayer saat memutar menarik arus puncak besar. Jangan ambil dari pin 3V3 XIAO. Beri kapasitor 470 µF di dekat VCC DFPlayer, ground bersama. INMP441 dan OLED dari 3V3. Jauhkan kabel mikrofon dari kabel speaker.

## 3. Arsitektur Device B

| Eksekusi | Prioritas | Memiliki | Tugas |
|---|---|---|---|
| `loop()` (UI) | 1 | I2C OLED, GPIO tombol | Debounce, short/long press, render OLED ≤10 FPS (I2C hanya jika isi layar berubah) |
| GatewayTask | 4 | State perangkat, `esp_now_send`, TX BLE | ESP-NOW dari A, perintah dan tombol, StateManager, antrean BLE (EVENT > SENSOR > AUDIO), publikasi UI |
| AudioCaptureTask | 5 | I2S | Baca INMP441, DC blocker, gain, ADPCM, queue chunk (buang yang terlama jika penuh) |
| LocalSensorTask | 6 | Sampling 5 MPU6050 lokal | 100 Hz berbasis deadline; frame 0 diselaraskan dengan awal sampling A; membungkus bus I2C dengan mutex |
| PlaybackTask | 3 | UART DFPlayer | Antrean ID, state machine BUSY, parser umpan balik |
| Task Wi-Fi/NimBLE | sistem | – | Callback hanya menyalin ke queue |

Prinsip: setiap peripheral punya satu pemilik. **Pengecualian: bus I2C** dipakai bersama OLED (loop/UI) dan sensor lokal, sehingga ada satu mutex (`i2c_bus`). Pembaruan OLED dikirim per baris ubin yang berubah (±3 ms per baris, bukan ±25 ms untuk seluruh layar), dan sampling yang gagal mendapatkan bus dalam 5 ms ditandai tidak valid (`lockTO`), bukan ditunda. State lintas task hanya lewat queue atau atomic. UI membaca snapshot (queue panjang 1, overwrite).

## 4. Tombol dan mode

Mode 0 (IDLE) adalah **tampilan jam**; perangkat boot di sini. Siklus mode (B1 pendek): **JAM → GESTURE → VOICE → JAM**. Berlaku dengan maupun tanpa ponsel.

| Konteks | B1 short | B1 long | B2 short | B2 long |
|---|---|---|---|---|
| Overlay Audio Playing (tertinggi) | – | – | Stop audio + kosongkan antrean | – |
| Overlay Connection Lost | Tutup overlay | – | Sinkron ulang A | – |
| Recording (diinisiasi aplikasi) | Terkunci | Ganti halaman | Minta stop (event ke app) | – |
| **JAM** (mode 0) | Ke GESTURE | Ganti wajah jam (digital, analog, kalender, diagnostik) | **Panel info 3 detik** | Stop audio |
| GESTURE | Ke VOICE | Ganti halaman (utama, diagnostik) | Start/stop sensor | Stop audio |
| VOICE | Ke JAM | Ganti halaman | Start/stop mic | Stop audio |
| BOTH (hanya dari aplikasi) | Ke JAM | Ganti halaman | Start/stop keduanya | Stop audio |
| Tanpa ponsel (semua mode di atas) | sama | sama | stream ditolak dengan pesan "HP BELUM TERHUBUNG" | + iklan BLE ulang dan sinkron A |

## 4A. Jam

- **Sumber waktu hanya aplikasi** (`SET_TIME`). Tidak ada menu pengaturan jam. Belum sinkron: layar menampilkan `--:--` dan ajakan membuka aplikasi. Waktu tidak disimpan saat daya mati.
- **Wajah jam** (B1 panjang): (1) digital besar dengan titik dua berkedip, bilah detik halus, dan tanggal; (2) analog dengan jarum detik menyapu halus plus jam digital; (3) kalender bulan berjalan dengan hari ini ditandai; (4) diagnostik.
- **Interaktif**: B2 pendek menampilkan panel info 3 detik (status HP/A/B, umur sinkronisasi, lama perangkat menyala). Teks dari aplikasi (`DISPLAY_TEXT`, mis. hasil STT) muncul sebagai banner 8 detik. Overlay "PLAYING" tetap berprioritas tertinggi.
- **Hemat dan anti burn-in**: layar jam meredup setelah 30 detik tanpa aktivitas (tombol, perintah, event membangunkan), dan konten bergeser 1 piksel per menit (pola 3×3).
- **Kembali otomatis**: tanpa ponsel dan tanpa aktivitas 45 detik, perangkat kembali ke jam (`CLOCK_IDLE_RETURN_MS`, 0 = nonaktif). Dengan ponsel, mode dikendalikan aplikasi.
- Konstanta ada di `config.h` (bagian "Jam"). Perintah Serial `t` mencetak waktu saat ini.

## 5. Kartu microSD

1. Isi `tools/vocabulary.csv` (id, teks, nama file sumber).
2. `python3 tools/gen_vocab.py tools/vocabulary.csv --header DeviceB/vocabulary.h` lalu upload ulang firmware B.
3. `python3 tools/gen_vocab.py tools/vocabulary.csv --sd-src <folder_rekaman> --sd-out <folder_sd>` membuat `MP3/0001.mp3` dst. Salin isi `<folder_sd>` ke root kartu (FAT32).

**Isi `vocabulary.csv` yang disertakan hanyalah contoh**; ganti dengan kosakata Anda.

## 6. Status verifikasi (jujur)

| Bagian | Status |
|---|---|
| ADPCM (encoder = referensi `audioop`, vektor uji) | Diuji di PC |
| Tombol, StateManager, antrean DFPlayer, parser DFPlayer, vocabulary, wrap teks | Diuji di PC (simulasi) |
| Generator vocabulary + kesetaraan normalisasi C++/Python (3009 kasus) | Diuji di PC |
| Device A + ESP-NOW A↔B | Diuji di hardware (Tahap 2–3) |
| Logika sensor lokal B: batcher, sinkronisasi awal, pemilihan sumber, pemulihan sensor (simulasi I2C) | Diuji di PC |
| Logika jam: konversi waktu (4008 kasus vs Python datetime), zona waktu, kabisat, penolakan masukan, sinkron ulang; tabel tombol baru | Diuji di PC |
| Tata letak OLED jam | Hanya dihitung lebar teksnya (18 pemeriksaan muat 128 px); **tampilan nyata belum dilihat** |
| NimBLE, I2S (INMP441), DFPlayer, OLED, tombol, sensor lokal B di hardware, berbagi bus I2C, integrasi | **Belum dikompilasi dan belum diuji di hardware** (hanya diperiksa sintaks terhadap stub) |

Titik yang paling mungkin perlu penyesuaian saat pertama kali dikompilasi:

0. **Font U8g2 untuk jam**: `u8g2_font_logisoso28_tn` (angka besar), `u8g2_font_10x20_tf`, `u8g2_font_6x10_tf`, `u8g2_font_5x7_tf`, serta fungsi `drawCircle/drawLine/drawDisc/drawFrame/setContrast/updateDisplayArea`. Titik dua pada jam digital sengaja digambar manual karena font angka (`_tn`) belum tentu memuat karakter ':'.

1. **NimBLE-Arduino**: nama/signature API ditulis untuk seri 2.x. Semua pemakaian ada di `ble_link.cpp` dan terdaftar di komentar paling atas file itu.
2. **I2S**: memakai `driver/i2s_std.h` (IDF 5.x). Urutan inisialisasi mengikuti contoh standar; kebenaran data mikrofon (bukan hening/derau) baru terbukti di hardware.
3. **U8g2**: nama kelas untuk SH1106/SSD1306 128×64 I2C. Jika layar salah, ganti `OLED_CONTROLLER_*`.
4. **DFPlayer**: perintah 0x12 (putar `/MP3/NNNN.mp3`), 0x16 (stop), 0x06 (volume), 0x48 (jumlah file). Perilaku klon dapat berbeda (terutama kode error dan pin BUSY).
5. **Bus I2C bersama (OLED + TCA9548A + 5 MPU6050)**: pull-up dari beberapa modul bekerja paralel (nilai gabungan lebih kecil, biasanya masih aman di 400 kHz). Jika muncul error I2C, turunkan `I2C_CLOCK_HZ`. Channel TCA B (`FINGER_TCA_CH`) adalah tebakan awal 0..4; sesuaikan dengan wiring Anda. Tiga channel TCA yang kosong tidak dipakai firmware.

## 6A. Diagnosis kehilangan paket A→B (koeksistensi radio)

**Temuan nyata (log 15:18, B sebagai penerima, tanpa ponsel):** dari ±1760 sampai ±2860 frame yang dikirim A, B hanya menerima 5 sampai 8 paket. Kehilangan ≥99%, padahal RSSI kuat (−38 sampai −46 dBm) dan jarak dekat. `badMac`, `badFmt`, `rxQdrop` = 0, sedangkan `txDrop` di A naik cepat (971 → 1534). Artinya paket dikirim A, tetapi tidak sampai ke callback terima B. Pada uji Tahap 3 (B tanpa BLE dan modul lain) kehilangan 0% pada jarak yang sama. **Penyebab belum dipastikan.**

Dugaan, berurutan menurut kemungkinan (semua belum terbukti):
1. Koeksistensi Wi-Fi/BLE: ESP-NOW dan BLE berbagi satu radio. Ini risiko yang dicatat sejak Tahap 4.
2. Modul lain yang ditambahkan sejak Tahap 3 (I2S, UART DFPlayer, OLED, sensor lokal B) mengganggu lewat beban CPU atau derau catu daya.
3. Mode hemat daya Wi-Fi yang dipaksa saat BLE aktif.
4. Catu daya B melorot saat radio aktif.

Alat isolasi di firmware (`config.h`): saklar `ENABLE_DISPLAY / ENABLE_LOCAL_SENSORS / ENABLE_PLAYBACK / ENABLE_AUDIO / ENABLE_BLE`, `COEX_PREFERENCE` (0 seimbang, 1 utamakan Wi-Fi, 2 utamakan BLE), `BLE_ADV_MIN_INT/MAX_INT`. Boot mencetak `[NOW] radio: channel=…, wifi_ps=…` dan baris `[RX]` memuat `cb/2s` (jumlah callback terima, sebelum filter apa pun).

Percobaan (jalankan berurutan, kirim 3 baris `[RX]` + baris `[BOOT] modul` + `[NOW] radio` tiap percobaan; A: `[STAT]` yang sama):

| # | Konfigurasi | Hasil yang diharapkan jika dugaan benar | Arti |
|---|---|---|---|
| R0 | Semua `ENABLE_*` = false, `COEX_PREFERENCE` = 0, sensor lokal off. Serial `s` | Loss ≈ 0% (seperti Tahap 3) | Baseline pulih; jika masih parah, penyebab bukan modul opsional (cek catu daya, A, atau regresi lain) |
| R1 | Hanya `ENABLE_BLE` = true (lainnya false), `COEX_PREFERENCE` = 0 | Loss tinggi | BLE (koeksistensi) penyebab utama |
| R2 | Sama dengan R1 tetapi `COEX_PREFERENCE` = 1 | Loss turun | Preferensi koeksistensi membantu; ukur dampaknya ke BLE |
| R3 | Semua modul true, `COEX_PREFERENCE` = 1 | Bandingkan dengan R2 | Jika loss kembali naik, ada penyumbang kedua (sensor lokal, OLED, audio) |
| R4 | R3 + ponsel terhubung (nRF Connect), idle lalu subscribe | Loss lebih besar dari R3 bila BLE terhubung memakan lebih banyak radio | Mengukur kondisi nyata |

Jika koeksistensi terbukti menjadi penyebab, opsi arsitektur (belum dikerjakan, perlu keputusan): kurangi jumlah paket ESP-NOW (3 frame per paket, butuh MTU ≥ 200), perpanjang interval koneksi BLE saat streaming gesture, atau pindahkan link A ke BLE.

## 7. Rencana uji saat aplikasi/perangkat siap

| # | Uji | Lulus jika |
|---|---|---|
| F1 | Kompilasi A dan B | Tanpa error |
| F2 | Boot B | Log: `[OLED] siap`, `[NOW] ESP-NOW siap`, `[DFP] kartu TF: N file`, `[AUDIO] siap`, `[BLE] siap` |
| F3 | Serial `s` lalu `x` | Sama seperti Tahap 3 (loss 0 pada jarak dekat) |
| F4 | OLED | Saat boot layar jam tampil; B1 pendek ke GESTURE menampilkan halaman utama (indikator STOP/REC); B1 panjang ganti halaman |
| F5 | Serial `k` | Trek 1, 2, 3 berurutan terdengar, event STARTED/ALL_DONE di log |
| F6 | Trek hilang (hapus 0002.mp3), `k` | Trek 2 dilewati, error singkat di OLED, trek 3 tetap diputar |
| F7 | Serial `a` lalu bicara | `[AUDIO] mic ON`, `audOvr=0`; saat trek diputar mic tampil `MUT` |
| F8 | nRF Connect (jika ada) | Terlihat service Signova, subscribe tiga karakteristik, kirim HELLO (`01 01 01`) menghasilkan HELLO |
| F9 | Aplikasi | Uji bertahap: MTU, SET_MODE, SENSOR_START, MIC_START, PLAY_TEXT |
| F10 | Simultaneous 10 menit | `frames lost`, `dropA/dropB`, `audOvr`, `notifFail` dicatat |
| F11 | Serial `c` | Sensor lokal terdeteksi di channel yang sama dengan `FINGER_TCA_CH` (ubah config jika berbeda); `0x3C` (OLED) tidak muncul karena berada di sisi hulu |
| F12 | Serial `s` lalu `x`, amati baris `B lokal` | `skipped=0`, `lockTO` kecil (catat nilainya), `rd_max_us` mendekati 3000 µs; baris `[SYNC]` melaporkan RTT |
| F13 | Saat sensor aktif, ubah teks OLED berulang (mis. DISPLAY_TEXT) | `lockTO` dan `skipped` tidak naik berarti; jika naik, kurangi frekuensi render atau naikkan `I2C_LOCK_TIMEOUT_MS` |
| F14 | Boot tanpa aplikasi | Layar jam: `--:--` dan "BELUM SINKRON"; B1 pendek menggilir JAM, GESTURE, VOICE, JAM; B1 panjang di jam mengganti wajah (4 tampilan); B2 pendek menampilkan panel info 3 detik |
| F15 | Tulis `05 01 00 F1 53 65 FA 00 A4 01` ke COMMAND (nRF Connect, setelah subscribe EVENT) | ACK OK; jam menampilkan Rabu, 15 Nov 2023 05:13:20 lalu berjalan; Serial `t` mencocokkan; STATUS flags bit6 = 1 |
| F16 | Sinkron lalu putuskan BLE, tunggu 10 menit | Jam tetap berjalan; catat selisih dengan jam acuan (drift) |
| F17 | Jam di mode GESTURE tanpa ponsel, diamkan 45 detik | Kembali otomatis ke jam; layar jam meredup setelah 30 detik, tombol membangunkan |
| F18 | Kirim `DISPLAY_TEXT` saat mode jam | Banner 8 detik di atas wajah jam |
