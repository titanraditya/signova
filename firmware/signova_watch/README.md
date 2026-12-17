# Firmware jam Signova (kanan + kiri)

Satu sketch untuk semua board. Target dipilih dengan `build.sh` (`right`, `hub`, `nodeA`, `nodeB`).

| | Jam kanan | Jam kiri (3 × ESP32-C3) |
|---|---|---|
| Board | 1 × XIAO ESP32-S3 | ESP utama (`hub`) + ESP-A + ESP-B, masing-masing 2 MPU6050 |
| Sensor | 6 × MPU6050 (palm + 5 jari) lewat TCA9548A | 6 × MPU6050, tanpa multiplexer: AD0 GND = 0x68, AD0 3V3 = 0x69 |
| Tombol / OLED / DFPlayer | ya | – (tanpa layar) |
| Koneksi | BLE langsung ke HP, nama `Signova-R` | ESP-A & ESP-B → BLE → ESP utama → BLE ke HP, nama `Signova-L` |

Kedua jam mengirim **paket yang sama** ke HP (protokol v1 di §6), jadi app dan alat Python tidak membedakannya.
Rincian jam kiri: §2A.

Perbedaan dari firmware lama (`firmware/Signova_firmware/`, tidak diubah):

- Ada sensor **palm**.
- Keluaran berupa **quaternion 50 Hz**, bukan data mentah 100 Hz.
- **Kedua jam tersambung langsung ke HP.** Tidak ada ESP-NOW, jadi masalah paket hilang ≥ 99% saat ESP-NOW + BLE dipakai bersamaan tidak terjadi.
- Tidak ada mikrofon (speech-to-text ada di app).

## 1. Menyiapkan Arduino IDE

| Item | Nilai |
|---|---|
| Board | `XIAO_ESP32S3` (paket esp32 3.x; diuji kompilasi dengan 3.3.11) |
| USB CDC On Boot | **Enabled** |
| Library | **NimBLE-Arduino 2.x**; jam kanan: **U8g2**; mode DMP saja: **MPU6050** (Electronic Cats) |

Buka `signova_watch/signova_watch.ino`, lalu atur `config.h`:

1. `SIGNOVA_SIDE`: `SIDE_RIGHT_WATCH` atau `SIDE_LEFT_WATCH`.
2. `SENSOR_TCA_CH`: channel TCA untuk palm, jempol, telunjuk, tengah, manis, kelingking (cek dengan perintah `c`).
3. `AXIS_MAP`: arah pemasangan chip tiap sensor (cek dengan perintah `a`, lihat §4).
4. Jam kanan: `OLED_CONTROLLER_SH1106` (1 = SH1106, 0 = SSD1306).

> **Jebakan opsi USB (ditemukan saat flash pertama, 2026-12-14).** Di paket esp32 3.3.x, nilai menu
> "USB CDC On Boot: Enabled" adalah `CDCOnBoot=default`; `CDCOnBoot=cdc` justru berarti **Disabled**.
> Kalau CDC mati, `Serial` keluar lewat UART0 (pin D6/D7 = DFPlayer) dan USB diam. `build.sh` sudah memakai
> `USBMode=hwcdc,CDCOnBoot=default`. Membuka port USB me-reset board (RTS = reset di ESP32-S3); itu normal.

Lewat terminal: `./build.sh` mengompilasi jam kanan dan ketiga firmware jam kiri (lihat §2A). `./build.sh right mahony upload /dev/ttyACM0` mengompilasi lalu meng-upload.

Ukuran hasil build: kanan ±592 KB, kiri ±575 KB (17% dari 3,3 MB). Mode DMP hanya +6 KB.

## 2. Wiring (XIAO ESP32-S3)

**Kedua jam**

| Fungsi | Pin XIAO | GPIO |
|---|---|---|
| I2C SDA → TCA9548A (+ OLED di jam kanan) | D4 | 5 |
| I2C SCL → TCA9548A (+ OLED) | D5 | 6 |
| LED status | LED bawaan | 21 |
| TCA9548A alamat | A0–A2 ke GND = 0x70 | |
| MPU6050 | AD0 ke GND (0x68), satu sensor per channel TCA | |

**Jam kiri**: TCA RESET → D3 (GPIO 4). Isi `PIN_TCA_RESET = -1` bila RESET diikat ke 3V3.

**Jam kanan**

| Fungsi | Pin XIAO | GPIO |
|---|---|---|
| Tombol B1 → GND | D0 | 1 |
| Tombol B2 → GND | D1 | 2 |
| DFPlayer BUSY | D3 | 4 |
| DFPlayer RX (lewat resistor 1 kΩ) | D6 | 43 |
| DFPlayer TX | D7 | 44 |
| OLED SDA/SCL | D4/D5 | 5/6 (bus sama dengan TCA, OLED **di depan** TCA, bukan di belakangnya) |
| TCA RESET | ke 3V3 | (D3 dipakai BUSY) |

- D2 (GPIO 3) adalah pin strapping, jangan dipakai.
- DFPlayer jangan diberi daya dari pin 3V3 XIAO. Pasang kapasitor 470 µF dekat VCC DFPlayer, dan satukan ground.
- Kartu SD: `MP3/0001.mp3`, `MP3/0002.mp3`, … (FAT32). Nomor file = ID yang dikirim app
  (`app/assets/config/audio_catalog.json`: kata 0001–0063, huruf A–Z 0101–0126, frasa 0201+).
  File dibuat dengan `python tools/make_watch_audio.py` (bawaan huruf; `--kinds word phrase` untuk sisanya) →
  `data/audio_sd/MP3/`; salin folder `MP3` ke akar kartu, cek dengan `python tools/audio_catalog.py check <kartu>`.
- Pin BUSY boleh tidak tersambung: firmware mendeteksinya pada trek pertama (sekali tunggu 1,5 s), sesudahnya akhir trek
  dibaca dari pesan "selesai" modul (pesan ulang < 200 ms setelah PLAY diabaikan agar huruf ejaan tidak terpotong).
- **Speaker berdengung ("diesel") saat jam dicolok USB ke laptop** (dicek 2026-12-14): ground loop / derau catu daya
  laptop, bukan firmware; hilang saat jam memakai baterai. Saat debug: cabut charger laptop atau kecilkan volume.

## 2A. Jam kiri: 3 × ESP32-C3 (BLE antar-ESP)

Keputusan user (2026-12-16): tangan kiri dirakit dengan 3 ESP32-C3. VCC/GND ketiganya sudah menyatu (satu baterai),
pin ESP tidak bisa disolder lagi, jadi **tanpa kabel data antar-ESP**: semuanya lewat BLE.

```
ESP-A  (2 MPU) ──BLE 50 paket/s──┐
                                 ├──► ESP utama (2 MPU, fusi 6 sensor) ──BLE──► HP  (FramePkt sama dengan jam kanan)
ESP-B  (2 MPU) ──BLE 50 paket/s──┘
```

- **ESP-A/ESP-B** (`node_main.cpp`) hanya membaca 2 MPU 100 Hz dan mengirim register mentah, 2 sampel per paket
  (`node_proto.h`, 60 B). Nama BLE `Signova-LA` / `Signova-LB`. Firmware sama, beda `SIGNOVA_NODE_ID`.
- **ESP utama** (`nodes.cpp`) menjadi BLE central ke ESP-A dan ESP-B (mencari, menyambung, menyambung ulang
  otomatis) sambil tetap peripheral untuk HP. Ini 3 koneksi, sesuai batas NimBLE. Fusi Mahony, kalibrasi gyro,
  kalibrasi accelerometer (NVS, per channel), dan semua perintah serial tetap di ESP utama seperti di jam kanan.
- **Penyelarasan waktu.** Data ESP-A/B tiba 5–30 ms terlambat (BLE). Tiap sampel diberi waktu ambil di jam
  ESP utama (`ClockMap`: dari paket tercepat, mengikuti drift kristal). Frame dikirim untuk waktu
  *sekarang − `NODE_FRAME_DELAY_MS`* (bawaan 100 ms), dan keenam sensor diinterpolasi ke waktu yang sama
  (`FramePkt.t_us` = waktu itu). Tanpa ini, galat jari sampai 17° saat tangan bergerak cepat (simulasi).
  Perintah `i` menampilkan persentase data jari yang terlambat. Kalau > 1%, naikkan `NODE_FRAME_DELAY_MS`.
- Kalau satu ESP putus, 2 jarinya ditandai tidak valid (`ok_mask`) setelah 300 ms, lalu tersambung lagi sendiri.
  Heading dilanjutkan dari pose relatif terakhir ke palm (`seedHinge`, palm diambil pada waktu sampel jari).

**Channel** (`SENSOR_TCA_CH` di `config.h`, hanya di firmware ESP utama): ch0 = ESP utama 0x68, ch1 = ESP utama 0x69,
ch2/ch3 = ESP-A 0x68/0x69, ch4/ch5 = ESP-B 0x68/0x69. Bawaan `{0,1,2,3,4,5}` = palm + jempol di ESP utama,
telunjuk + tengah di ESP-A, manis + kelingking di ESP-B. **TODO(user)**: cek dengan uji goyang (`w` /
`tools/watch_check_gui.py`). Mengubah urutan cukup dengan flash ulang ESP utama saja.

**Pin ESP32-C3 Super Mini** (sama untuk ketiga ESP)

| Fungsi | Pin di board |
|---|---|
| I2C SDA → kedua MPU | `SDA` = GPIO8 |
| I2C SCL → kedua MPU | `SCL` = GPIO9 |
| MPU pertama: AD0 → GND | alamat 0x68 |
| MPU kedua: AD0 → 3V3 | alamat 0x69 |

GPIO8 juga terhubung ke LED biru bawaan dan GPIO9 ke tombol BOOT (keduanya pin strapping). Pull-up I2C menjaga
keduanya HIGH saat menyala, jadi boot normal. Jangan tekan BOOT saat jalan, dan LED biru boleh berkedip samar
(itu lalu lintas I2C). LED status tidak dipakai. Board lain: `FQBN_C3=... ./build.sh hub`.

**Flash** (tiap board lewat USB-nya sendiri):

```
./build.sh hub   mahony upload /dev/ttyACM0     # ESP utama (yang memegang palm)
./build.sh nodeA mahony upload /dev/ttyACM0     # ESP-A
./build.sh nodeB mahony upload /dev/ttyACM0     # ESP-B
```

**Cek pertama.** Di tiap node (Serial 115200), boot harus berbunyi `sensor 0x68: OK` dan `sensor 0x69: OK`.
Perintah node: `i` info, `c` scan I2C, `r` data mentah. Di ESP utama, boot menunggu ESP-A/B maksimal 8 s, lalu
`[IMU] ... ch2: OK (ESP-A 0x68)`. Perintah `i` menampilkan status ESP-A/B (paket, sampel hilang, terlambat), dan
`c` menampilkan scan bus + status node. Selanjutnya sama dengan jam kanan (`w`, `a`, `watch_check_gui.py --accel`).

## 3. LED dan tombol

| LED | Arti |
|---|---|
| Kedip cepat (5×/s) | Kalibrasi gyro: **diamkan tangan** |
| Kedip singkat tiap 1 s | Belum tersambung (iklan BLE) |
| Kedip pelan | Tersambung, belum streaming |
| Menyala terus | Streaming ke HP |
| Kedip sangat cepat terus-menerus | `AXIS_MAP` salah, firmware berhenti (lihat Serial) |

**Tombol jam kanan.** Firmware hanya mengirim kejadian `tekan` (lepas < 1 s) atau `tahan` (≥ 1 s, dikirim saat masih ditahan). **Artinya ditentukan app.** Rencana yang disetujui:

| Tombol | Fungsi di app |
|---|---|
| B1 tekan | **YA** di kartu Confirm |
| B2 tekan | **BUKAN** |
| B1 tahan | Kalibrasi pose (tangan datar ±2 s) |
| B2 tahan | Jeda / lanjut pengenalan |

Dengan ini, kartu Confirm bisa dijawab tanpa meraih HP. OLED menampilkan `B1: YA   B2: BUKAN` bila app mengirim teks dengan flag prompt.

## 4. Uji pertama (Serial Monitor 115200, perintah satu huruf)

| Perintah | Fungsi |
|---|---|
| `h` | bantuan |
| `i` | info: sensor ok, BLE, MTU, statistik frame/overrun/I2C |
| `c` | scan channel TCA 0–7: tiap channel sensor harus menampilkan `0x68` |
| `w` | sensor mana yang bergerak (6 s): goyangkan satu jari, lihat channel mana yang menyala |
| `a` | **cek sumbu**: accelerometer tiap sensor dalam sumbu kontrak |
| `g` | kalibrasi gyro (diamkan tangan 2 s) |
| `b` | bias gyro tiap sensor |
| `s` | CSV 50 Hz on/off (format kontrak Fase 4, untuk `recorder.py`) |
| `k`, `d` | jam kanan: tes audio `0001.mp3`, tes teks OLED |
| `p <isi>` + Enter | jam kanan: putar trek, mis. `p CILV` (eja C I L V = 0103 0109 0112 0122), `p 101`, `p 3 101` (maks. 16) |
| `+`, `-` | jam kanan: volume DFPlayer ±1 (0–30; bawaan 28: 30 pecah di speaker jam) |

**Urutan uji:**

1. **Boot.** Log harus menampilkan 6 baris `[IMU] ... OK`, lalu `[CAL] hasil kalibrasi gyro: OK` (diamkan tangan saat menyalakan).
2. **`c`.** Tiap channel di `SENSOR_TCA_CH` harus menampilkan `0x68`. Kalau tidak cocok, ubah `SENSOR_TCA_CH`. (Di jam kanan `0x3C` = OLED muncul di semua channel karena berada di depan TCA; itu normal.)
3. **`a` (cek sumbu).** Lakukan tiga pose; setiap sensor harus terbaca seperti tabel:

   | Pose | Yang benar untuk SEMUA sensor |
   |---|---|
   | Tangan datar, telapak ke bawah, jari lurus ke depan | atas = **+Z** (Z ≈ +9,8) |
   | Jari lurus menunjuk ke bawah | atas = **−X** (X ≈ −9,8) |
   | Tangan kanan: sisi jempol ke atas (telapak menghadap kiri) | atas = **+Y** |
   | Tangan kiri: sisi kelingking ke atas | atas = **+Y** |

   Jempol dicek dengan arah ruasnya sendiri (X = arah ruas ke ujung jempol). Kalau ada yang salah, ubah baris sensor itu di `AXIS_MAP`. Contoh: chip terpasang terbalik dengan X ke pergelangan dan Z ke telapak, maka `{-1, 2, -3}`. Firmware menolak peta yang bukan rotasi (det ≠ +1). Kalau peta yang "benar" ternyata det −1, berarti pengamatan salah satu pose keliru.

4. **`s`.** Gerakkan tangan; baris CSV mengalir 50/s. Kolom kuaternion yang semuanya `0.0000` berarti sensor itu tidak aktif.
5. **BLE** dengan app nRF Connect: lihat §6.

## 4A. Alat cek di laptop (sebelum app)

**Cara termudah: jendela panduan (tanpa mengetik)**

```
.venv/bin/python tools/watch_check_gui.py          # jam asli lewat USB
.venv/bin/python tools/watch_check_gui.py --demo   # coba alurnya dengan jam tiruan
```

Langkah dengan tombol besar: sambung → kalibrasi gyro → goyang tiap jari (mencari urutan channel TCA) →
3 pose tangan (mencari `AXIS_MAP`) → tombol, OLED, suara (jam kanan). Hasil (usulan `SENSOR_TCA_CH` / `AXIS_MAP`
+ semua pengukuran) disimpan ke `reports/watch_check/<kanan|kiri>_<waktu>.json` dan `.txt`.

**Tangan 3D di browser (paling mudah dilihat)**

```
.venv/bin/python tools/watch_hand_web.py          # USB;  --ble = Bluetooth;  --demo = tanpa jam
```

- Halaman terbuka sendiri (http://127.0.0.1:8765): tangan 3D berbayang, seret untuk memutar, scroll untuk zoom.
- Tombol **Kalibrasi (tangan datar)**, pilihan sudut pandang, dan tombol **Selesai**.
- Panel tekukan tiap jari.

**Tangan 3D langsung ("motion capture", versi plot matplotlib)**

```
.venv/bin/python tools/watch_hand3d.py            # USB
.venv/bin/python tools/watch_hand3d.py --ble      # Bluetooth
.venv/bin/python tools/watch_hand3d.py --demo     # tanpa jam
```

- Tahan tangan datar 2 detik di awal (kalibrasi pose).
- Tombol: `c` kalibrasi ulang, `v` ganti sudut pandang, `q` keluar.
- Orientasi telapak terukur penuh. Tiap jari hanya punya satu ruas yang terukur; ruas lainnya diperkirakan
  (`signova/hand_model.py`).

**USB: plot sudut tekuk langsung + rekam**

Perintah:

```
.venv/bin/python tools/watch_serial.py                     # deteksi port otomatis, jendela plot
.venv/bin/python tools/watch_serial.py --out data/glove/raw/tes1.csv
.venv/bin/python tools/watch_serial.py --no-plot           # teks saja
.venv/bin/python tools/watch_serial.py --replay data/glove/raw/tes1.csv
```

Cara pakai:

- Alat mengirim `s` (CSV 50 Hz) sendiri, dan mematikannya lagi saat keluar.
- Di awal: tahan tangan **datar dan diam**. Kalibrasi pose berjalan 2 s setelah mulai, selama 1,5 s.
- Kalibrasi ulang: tombol `c` di jendela plot, atau `c` + Enter di terminal.
- Plot menampilkan sudut tekuk 5 jari (definisi sama dengan plot video virtual) dan status valid tiap sensor.
- Ringkasan di akhir: frame hilang dan rentang tekuk tiap jari.
- Port USB hanya bisa dipakai satu program: tutup Serial Monitor dulu.

**Bluetooth: kedua jam sekaligus, tanpa HP**

Perintah:

```
.venv/bin/python tools/watch_ble.py --scan                 # daftar jam terdekat
.venv/bin/python tools/watch_ble.py                        # sambung kanan + kiri, status tiap detik
.venv/bin/python tools/watch_ble.py --side R --record data/glove/raw/ble_tes1.csv
```

Cara pakai:

- Bluetooth laptop harus menyala.
- Jam tidak boleh sedang tersambung ke HP: satu jam = satu koneksi.
- Tiap detik tampil per jam: fps, frame hilang, sensor valid (P palm, J jempol, T telunjuk, E tengah, M manis,
  K kelingking), dan sudut tekuk setelah `c`.
- Tombol, audio, dan hasil kalibrasi gyro tampil saat terjadi.
- Perintah yang bisa diketik:

  | Perintah | Fungsi |
  |---|---|
  | `c` | kalibrasi pose |
  | `g` | kalibrasi gyro |
  | `t teks` / `y teks` | teks ke OLED (`y` dengan petunjuk YA/BUKAN) |
  | `p 1 2` | putar trek |
  | `v 20` | volume |
  | `x` | hentikan audio |
  | `i` | status |
  | `q` | keluar |

- Waktu jam dipetakan ke waktu laptop lewat PING. Rekaman menyimpan keduanya, jadi data kanan dan kiri bisa
  digabung berdasarkan waktu. Ringkasan akhir menampilkan drift jam (ppm).

**Test** (`tests/test_watch_tools.py`, 13 test):

- decoder Python dicek terhadap struct C++ firmware (dikompilasi saat test);
- kalibrasi pose dengan yaw dan salah pasang sensor ±7°;
- logika alat BLE tanpa radio;
- plot dirender tanpa layar;
- `watch_serial.py` ujung-ke-ujung melawan **firmware simulasi** lewat port serial virtual. Rentang tekuk
  terukur sama dengan kebenaran simulasi (40/90/70/60/50°), 0 frame hilang.

Belum diuji dengan radio Bluetooth sungguhan (laptop dan jam).

## 4B. Kalibrasi accelerometer (sekali per glove)

MPU6050 murah salah skala/offset beberapa persen per sumbu. Contoh di jam kanan: |a| diam 8,0 m/s² di satu posisi,
10,3 m/s² di posisi lain. Di luar ±15 % dari 1 g, filter tidak memakai accelerometer, sehingga koreksi kemiringan berhenti.

| | Kapan | Siapa |
|---|---|---|
| Accelerometer (offset + skala per sumbu) | **sekali per glove**; ulangi bila sensor diganti | GUI mengukur, **jam menyimpan di flash (NVS)**, firmware menerapkan setiap menyala |
| Bias gyro | tiap menyala, otomatis | firmware |
| Pose (tangan datar) | tiap mulai memakai | app (tahan B1) |

Cara:

```
.venv/bin/python tools/watch_check_gui.py --accel
```

- Pakai glove, jari lurus, tahan diam dalam 6 arah: telapak bawah, telapak atas, sisi jempol atas, sisi kelingking
  atas, jari ke atas, jari ke bawah. GUI merekam otomatis begitu tangan diam 1 s.
- GUI menghitung koreksi per sensor (*ellipsoid fit*) dan menampilkan galat sebelum → sesudah.
- **Simpan ke jam**, lalu **Periksa**: semua sensor saat diam harus terbaca ±9,81 m/s².
- Koreksi disimpan per **channel TCA**: tetap ikut sensor fisiknya walau `SENSOR_TCA_CH` diubah, dan tidak hilang saat
  firmware di-flash ulang.

Perintah serial di baliknya:

| Perintah | Fungsi |
|---|---|
| `r` | aliran accelerometer mentah 25 Hz (`A,…`) |
| `K <ch> ox oy oz sx sy sz` | simpan koreksi: `a = (a_mentah − o) · s` |
| `K <ch> clear` | hapus koreksi |
| `b` | tampilkan bias gyro dan koreksi accel |

## 5. Fusi sensor

- **Mahony (bawaan, `FUSION_MODE_MAHONY`).**
  - Accel ±8 g, gyro ±2000°/s, dibaca 100 Hz. Filter Mahony di ESP32 menghasilkan kuaternion 50 Hz.
  - Gain Kp = 0,3. Selama 2 detik setelah start, Kp = 5 agar cepat konvergen.
  - Accel hanya dipakai bila |a| dalam 15% dari 1 g.
- **Bias gyro.**
  - Dikalibrasi saat boot: tangan diam 2 s, diulang sampai 15× bila tangan bergerak. Kriteria diam memaklumi getaran
    mikro tangan yang memakai glove (std gyro < 2°/s, beda paruh jendela < 0,6°/s, arah gravitasi < 1°).
  - Bisa diulang dengan perintah `g` atau dari app.
  - Diperhalus otomatis setiap kali sensor diam 2 detik.
  - Penting: test simulasi menunjukkan bias 0,6°/s yang tidak dikoreksi menggeser yaw palm ±12° dalam 25 s.
- **DMP (cadangan, `FUSION_MODE_DMP`).**
  - Kuaternion dari chip (MotionApps 2.0), FIFO diatur ke 50 Hz.
  - Accel tetap **±2 g**, sehingga `acc_palm` (fitur 30) bisa terpotong saat gerak cepat.
  - Offset gyro hasil kalibrasi ditulis ke register chip.
  - **Baru dicek kompilasinya.** Skala dan laju FIFO perlu dipastikan di hardware: dengan `s`, baris harus 50/s; dengan `i`, `overrun` tidak naik.
- **Membandingkan keduanya.** Rekam gerakan yang sama dengan kedua mode, lalu bandingkan dengan video webcam (validasi Fase 4). Paket BLE ditandai mode fusinya (`flags` bit1), jadi rekaman tidak tercampur.

Hasil test simulasi (`tests/run_host_tests.sh`, 59 test):

- Gerak tangan terus-menerus dengan percepatan 3 m/s²: kemiringan meleset maks. 4°, rata-rata 2,4°.
- Kuaternion relatif jari setelah kalibrasi pose: < 0,5°.

## 6. Protokol BLE v1 (sumber: `protocol.h`)

Service `53494e4f-5641-4f00-8000-000000000100`:

| Karakteristik | UUID akhiran | Properti | Isi |
|---|---|---|---|
| COMMAND | `…0101` | write | `[cmd][seq][payload]` |
| FRAME | `…0102` | notify | `FramePkt` 70 B, 50 Hz |
| EVENT | `…0103` | notify | `[type][seq][payload]` |

**Urutan sambung:**

1. Sambung.
2. **Minta MTU ≥ 73** (app: 247).
3. Subscribe EVENT dan FRAME.
4. Kirim `HELLO`.
5. Kirim `STREAM_START`.

Iklan BLE: UUID service di paket iklan, nama (`Signova-R`/`-L`) di *scan response*; cari jam berdasarkan UUID service.
HP boleh tersambung ke dua jam sekaligus. Saat terputus, streaming berhenti dan iklan BLE dimulai lagi otomatis.

**FramePkt (70 B, little-endian)**

| Offset | Tipe | Isi |
|---|---|---|
| 0 | u8 | `0x10` |
| 1 | u8 | flags: bit0 bias gyro ok, bit1 fusi DMP, bit2 sedang kalibrasi gyro, bit3 ada sensor di-reset (yaw-nya mulai ulang) |
| 2 | u16 | seq (+1 per frame; selisih > 1 = frame hilang) |
| 4 | u32 | `t_us` waktu sampel (micros jam) |
| 8 | 6×4×i16 | kuaternion absolut (w,x,y,z) /16384: palm, jempol, telunjuk, tengah, manis, kelingking; body → dunia (Z atas, yaw bebas) |
| 56 | 3×i16 | gyro palm /500 = rad/s (frame sensor palm, bias dikurangi) |
| 62 | 3×i16 | accel palm /100 = m/s² **termasuk gravitasi** (frame sensor palm) |
| 68 | u8 | ok_mask: bit i = sensor i valid di frame ini |
| 69 | u8 | cadangan |

**Perintah**

| cmd | Nama | Payload | Catatan |
|---|---|---|---|
| 0x01 | HELLO | – | → EV_HELLO + ACK |
| 0x02 | PING | – | → EV_PONG `[t_us u32]` (tanpa ACK) |
| 0x03 | GET_STATUS | – | → EV_STATUS + ACK |
| 0x04 | STREAM_START | – | MTU < 73 → status 4; FRAME belum di-subscribe → 7 |
| 0x05 | STREAM_STOP | – | |
| 0x06 | GYRO_CAL | – | → EV_GYRO_CAL setelah ±1 s |
| 0x07 | SET_TIME | `epoch_utc u32, tz_menit i16` | jam di OLED |
| 0x20 | DISPLAY_TEXT | `flags` (bit0 = tampilkan "B1: YA B2: BUKAN"), teks UTF-8 ≤ 120 B | hanya kanan; teks kosong = hapus; non-ASCII tampil `?` |
| 0x30 | PLAY | `flags` (bit0 = tambahkan ke antrean), `n`, `n × u16` ID | hanya kanan; maks. 16 ID |
| 0x31 | AUDIO_STOP | – | hanya kanan |
| 0x32 | SET_VOLUME | `0..30` | hanya kanan |

ACK `[cmd][status]`, status:

| Kode | Arti |
|---|---|
| 0 | OK |
| 1 | parameter salah |
| 2 | state salah |
| 3 | tidak didukung (mis. layar di jam kiri) |
| 4 | MTU kurang |
| 5 | perintah tak dikenal |
| 6 | antrean penuh |
| 7 | belum subscribe |

**Event**

| type | Nama | Payload |
|---|---|---|
| 0x81 | ACK | `[cmd][status]` (seq = seq perintah) |
| 0x82 | STATUS | 24 B, tiap 1 s: side, fusion, ok_mask, state (bit0 streaming, bit1 bias ok, bit2 kalibrasi, bit3 jam diset, bit4 audio), mtu u16, cadangan u16, uptime_s, frames_sent, notify_fail, sample_overrun (u32) |
| 0x83 | BUTTON | `[tombol 1/2][1 tekan, 2 tahan]` |
| 0x84 | AUDIO | `[1 mulai, 2 selesai, 3 error, 4 dihentikan][id u16]` |
| 0x85 | HELLO | 16 B: proto_ver, side (0 kiri, 1 kanan), fw major/minor, fusion, n_sensors, rate_hz u16, caps u16 (1 tombol, 2 OLED, 4 DFPlayer), gyro_units u16, acc_units u16, acc_fs_g, min_mtu |
| 0x86 | PONG | `[t_us u32]` |
| 0x87 | GYRO_CAL | `[0 ok, 1 tangan bergerak, 2 tak ada sensor][ok_mask]` |

## 7. Catatan untuk app / recorder

- **Kalibrasi pose ada di app**, bukan di firmware. Saat tangan datar (B1 tahan), simpan `q_ref` tiap sensor. Sejak itu:
  - `q_rel = q_palm⁻¹ ⊗ q_jari` lalu `q_rel_cal = q_ref_rel⁻¹ ⊗ q_rel`;
  - yaw `q_palm` disetel supaya pose kalibrasi = identitas (arah "maju" = arah jari saat kalibrasi).
- **Gravitasi** dikurangi di app: `acc_lin = acc − R(q_palm)ᵀ·(0,0,9,81)`.
- **Tangan kiri.** Sumbu kontrak (X ke ujung jari, Z keluar punggung, Y = Z × X) membuat Y kiri mengarah ke kelingking. Pencerminan ke "setara tangan kanan" (seperti model `two26`) dilakukan di app.
- **Menyelaraskan dua jam.**
  - Tiap jam punya `t_us` sendiri. App mengirim `PING` ke tiap jam, lalu memetakan `t_us` ke jam HP (`offset = t_hp_kirim + RTT/2 − t_us`). Ulangi tiap ±10 s untuk mengikuti drift.
  - Gabungkan frame kiri dan kanan berdasarkan waktu HP hasil pemetaan, bukan `seq`.
- **Frame hilang:** `seq` melompat → slerp di app (seperti rencana §7 spesifikasi app).

## 8. Test di PC

`tests/run_host_tests.sh` menguji bagian murni (tanpa Arduino), 81 test:

- matematika kuaternion;
- inisialisasi dari gravitasi;
- 24 peta sumbu (vektor vs kuaternion);
- konvergensi Mahony, gerbang accel, simulasi gerak 30 s (palm + jari tertekuk, percepatan linear, derau, bias);
- deteksi diam / bias;
- tata letak paket;
- tombol (pantulan, tahan);
- frame dan parser DFPlayer;
- paket ESP-A/B → ESP utama (tata letak, bit valid, seq hilang / wrap / sambung ulang).

### Simulasi seluruh firmware di laptop (`tests/sim/run_sim.sh`)

Kode firmware yang **sama persis** (setup/loop, task sensor, BLE, OLED, DFPlayer, tombol) dijalankan di PC dengan
perangkat keras tiruan. Bagian yang ditiru:

- TCA9548A + 6 MPU6050 dengan model register (reset, sleep, skala penuh, baca 14 byte);
- gerak tangan (palm berputar, jari menekuk s.d. 90°, percepatan 2,5 m/s²), bias gyro ±1°/s dan derau;
- tombol, pin BUSY DFPlayer, lalu lintas I2C OLED (±3 ms per baris di bus yang sama);
- "HP" yang menyambung, mengirim perintah, dan memeriksa semua paket.

Skenario jam kanan (±11 s, 28 pemeriksaan):

- boot + kalibrasi gyro;
- HELLO / SET_TIME / STREAM_START;
- gerak 5 s;
- tekan B1, tahan B2;
- teks OLED dengan petunjuk YA/BUKAN;
- antrean audio 2 trek;
- perintah salah;
- **jari manis dicabut lalu dipasang**;
- CSV serial;
- GYRO_CAL saat bergerak dan saat diam;
- BLE putus, lalu tersambung dengan MTU 23.

Jam kiri: 18 pemeriksaan. Hasil:

| Pemeriksaan | Hasil |
|---|---|
| Frame | 50,00 Hz, 0 celah |
| Sudut jari (q_rel) setelah kalibrasi pose | galat maks. 0,6° |
| Palm setelah kalibrasi | galat maks. 2,9° |
| Bias gyro ±1°/s | terkoreksi saat boot |
| Bus I2C | 0 pemakaian bersamaan dari ±12 000 transaksi |
| Siklus sensor terlewat | ≤ 2 dari 1060 |

**Jam kiri 3 ESP** (`run_sim.sh hub` / `node`):

- *ESP utama* (23 pemeriksaan): firmware ESP utama asli dengan 2 MPU sendiri dan ESP-A/ESP-B tiruan lewat BLE
  (latensi acak 5–25 ms, 2% paket tertunda +80 ms, 1% paket hilang, ESP-B putus 0,6 s lalu menyala lagi).
  Hasil: frame 50,00 Hz tanpa celah; 6 sensor terdeteksi saat boot dan ikut kalibrasi gyro; q_rel jari maks.
  2,5° selama gerak 5 s; ESP-B tersambung lagi 0,12 s setelah menyala; data jari terlambat 1,9% (jeda 100 ms).
  Setelah sambung ulang saat tangan berakselerasi 2,5 m/s², q_rel jari ESP-B meleset 14° (tanpa percepatan
  linear: 2,4°). Seed mengambil gravitasi dari accelerometer jari, sama seperti jam kanan. Kalibrasi pose
  ulang di app menghapusnya.
- *Node* (8 pemeriksaan): firmware node asli dengan 2 MPU tiruan dan "ESP utama" tiruan. Hasil: 50 paket/s,
  seq dan waktu kontinu; kirim hanya saat tersambung; 0x69 dicabut → bit valid hilang, 0x68 tetap, bit reset
  sekali saat dipasang; nilai mentah = chip.

Perbaikan yang ditemukan lewat simulasi jam kiri: jari berkedip hilang saat paket telat > 60 ms (kini memakai
orientasi terakhir sampai 300 ms); palm dan jari dari waktu berbeda (galat 17° → penyelarasan waktu); seed
sambung ulang memakai palm "sekarang", bukan pada waktu sampel jari.

Yang **tidak** bisa diuji di sini: radio BLE sungguhan, timing I2C asli, sensor fisik, dan mode DMP.

Perbaikan yang ditemukan lewat simulasi:

1. Event STATUS (26 B) sempat terkirim sebelum MTU dinaikkan, sehingga terpotong. Sekarang event ditahan sampai MTU cukup.
2. Sensor yang tersambung ulang dulu mulai dari yaw sembarang (q_rel meleset ±8° permanen). Sekarang heading dilanjutkan
   dari pose relatif terakhir ke palm, ditambah tekuk engsel (sumbu Y) yang dicari dari gravitasi (`seedHinge`).
   Hasilnya ≤ 3,2° setelah 0,6 s, tanpa kalibrasi ulang.
3. Selang percobaan sambung ulang sensor diturunkan dari 500 ke 200 ms.

## 9. Status verifikasi

| Bagian | Status |
|---|---|
| Matematika fusi, peta sumbu, sambung-ulang sensor, paket, tombol, frame DFPlayer | Diuji di PC (63 test lulus) |
| Seluruh firmware dengan perangkat keras tiruan | Simulasi di PC lulus: kanan 33, kiri ESP utama 23, kiri node 8 |
| Kompilasi kanan (Mahony/DMP), kiri hub/nodeA/nodeB (ESP32-C3 Super Mini) | Lulus (arduino-cli, esp32 3.3.11, NimBLE 2.5.1, U8g2 2.36, MPU6050 1.4.5), tanpa warning |
| Jam kiri 3 ESP: BLE antar-ESP sungguhan, latensi nyata, jangkauan di tangan | **Belum diuji di hardware** |
| Sensor nyata, TCA, BLE, OLED, DFPlayer, tombol, waktu sampling, bus I2C bersama OLED | **Belum diuji di hardware** |
| Mode DMP (laju 50 Hz, skala, offset gyro) | **Hanya kompilasi** |

Bagian yang paling mungkin perlu disetel saat pertama dicoba:

1. `SENSOR_TCA_CH` dan `AXIS_MAP` (pasti, sesuai pemasangan).
2. Gain Mahony (`MAHONY_KP`) setelah membandingkan dengan video.
3. OLED: jenis controller. Kalau `overrun` di `i` naik terus, render OLED terlalu sering.
4. DFPlayer klon: perilaku pin BUSY.
