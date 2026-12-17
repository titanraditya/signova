# Signova – Protokol BLE Device B ↔ Aplikasi Android (v1)

Dokumen ini adalah kontrak antara firmware Device B dan aplikasi. Semua angka multi-byte **little-endian**. Sumber kebenaran kode: `DeviceB/app_protocol.h`.

## 1. GATT

Device B adalah **peripheral**, ponsel adalah **central**. Nama iklan: `Signova-B`. Satu service, empat karakteristik:

| Nama | UUID | Properti | Isi |
|---|---|---|---|
| Service | `53494e4f-5641-4f00-8000-000000000001` | – | – |
| COMMAND | `53494e4f-5641-4f00-8000-000000000002` | Write (with response) | Perintah app → B |
| EVENT | `53494e4f-5641-4f00-8000-000000000003` | Notify | ACK, STATUS, EVENT, PONG, HELLO |
| SENSOR | `53494e4f-5641-4f00-8000-000000000004` | Notify | Data 5 MPU6050 |
| AUDIO | `53494e4f-5641-4f00-8000-000000000005` | Notify | Audio mikrofon (IMA-ADPCM) |

## 2. Prosedur koneksi (Android)

Urutan ini wajib; B menolak streaming jika syaratnya belum terpenuhi.

1. Scan dengan filter service UUID di atas, lalu `connectGatt`.
2. `requestMtu(517)`. Tunggu callback dan **pastikan MTU ≥ 185** (`APP_MIN_MTU`). Jika lebih kecil, B menjawab `AST_MTU_TOO_SMALL` pada perintah streaming.
3. `requestConnectionPriority(CONNECTION_PRIORITY_HIGH)`. Firmware B juga mengajukan interval 15–30 ms.
4. `discoverServices`.
5. Aktifkan notifikasi (tulis CCCD) pada **EVENT**, **SENSOR**, **AUDIO**. Lakukan satu per satu (tunggu `onDescriptorWrite` sebelum yang berikutnya). Sensor dan audio hanya perlu di-subscribe jika akan dipakai, tetapi **EVENT wajib**.
6. Kirim `HELLO`. Jawabannya: `AEV_HELLO` + `AEV_ACK`.
7. Aplikasi diharapkan berjalan sebagai **foreground service** selama streaming agar tidak dibatasi sistem.

Batas tulis: satu perintah **maksimal 180 byte** (di atas itu ditolak diam-diam oleh B dan dihitung sebagai write buruk). Teks panjang harus dipecah.

Saat ponsel terputus, B otomatis: menghentikan sensor dan mikrofon, membatalkan recording, mengosongkan antrean, dan mulai mengiklankan lagi. Setelah tersambung ulang, ulangi langkah 2–6 dan kirim `GET_STATUS`. Audio yang sedang diputar DFPlayer tidak dihentikan.

## 3. Format umum

- **COMMAND** (app → B): `[type u8][seq u8][payload…]`. `seq` dipilih aplikasi dan dikembalikan pada ACK.
- **EVENT** (B → app): `[type u8][seq u8][payload…]`. Pada `AEV_ACK` dan `AEV_PONG`, `seq` = seq perintah. Pada pesan lain, `seq` = penghitung naik milik B.

### 3.1 Perintah

| type | Nama | Payload | Catatan |
|---|---|---|---|
| 0x01 | HELLO | `[app_proto_ver]` | Jawab: `AEV_HELLO` lalu ACK |
| 0x02 | SET_MODE | `[mode]` 0 IDLE (= tampilan jam), 1 GESTURE, 2 VOICE, 3 BOTH | Ditolak saat recording. Stream yang tidak diizinkan mode baru dihentikan |
| 0x03 | PING | – | Jawab: `AEV_PONG` (tanpa ACK) |
| 0x04 | GET_STATUS | – | Jawab: `AEV_STATUS` + ACK |
| 0x05 | SET_TIME | `[epoch_utc_s u32][ms u16][tz_offset_min i16]` (8 B) | Sinkronisasi jam (lihat §6A). Masukan di luar rentang: `BAD_PARAM`, jam tidak berubah |
| 0x10 | SENSOR_START | `[flags]` bit0 = recording, `[sources]` (opsional) bit0 = Device A, bit1 = sensor lokal B; default 3 (keduanya) | Mode harus GESTURE atau BOTH. Mengganti `sources` saat berjalan ditolak (`BAD_STATE`): hentikan dulu |
| 0x11 | SENSOR_STOP | – | Idempoten |
| 0x12 | MIC_START | `[flags]` bit0 = recording | Mode harus VOICE atau BOTH |
| 0x13 | MIC_STOP | – | Idempoten |
| 0x20 | DISPLAY_TEXT | `[flags]` bit0 = append, `[teks UTF-8 ≤160 B]` | Karakter non-ASCII tampil sebagai `?` di OLED |
| 0x30 | PLAY_IDS | `[flags]` bit0 = append, `[n]`, `n × u16` | n 1..32, ID ≠ 0. Bit0 = 0 berarti ganti (hentikan yang sedang diputar) |
| 0x31 | PLAY_STOP | – | Hentikan audio dan kosongkan antrean |
| 0x32 | SET_VOLUME | `[0..30]` | |
| 0x33 | PLAY_TEXT | `[flags]` bit0 = append, `[teks]` | Firmware mencocokkan kata/frasa ke ID (lihat §8) |

Setiap perintah (kecuali PING) dijawab `AEV_ACK`: payload `[cmd u8][status u8]`.

| status | Arti |
|---|---|
| 0 | OK |
| 1 | BAD_PARAM |
| 2 | BAD_STATE (mode tidak mengizinkan) |
| 3 | BUSY_RECORDING |
| 4 | MTU_TOO_SMALL |
| 5 | UNKNOWN_CMD |
| 7 | QUEUE_FULL (antrean audio) |
| 9 | NOT_SUBSCRIBED (belum subscribe EVENT atau karakteristik datanya) |

### 3.2 Pesan dari B

| type | Nama | Payload |
|---|---|---|
| 0x81 | ACK | `[cmd][status]` |
| 0x82 | STATUS | 29 B (di bawah). Dikirim 1 Hz dan setiap ada perubahan |
| 0x83 | EVENT | `[code][a][b u16]` |
| 0x84 | PONG | – |
| 0x85 | HELLO | 15 B (di bawah) |

**STATUS (29 B)**

| Offset | Tipe | Field |
|---|---|---|
| 0 | u8 | mode |
| 1 | u8 | flags: bit0 sensor, bit1 mic, bit2 mic di-mute, bit3 rec gesture, bit4 rec voice, bit5 sedang memutar, bit6 jam sudah sinkron |
| 2 | u8 | link A: 0 NEVER, 1 CONNECTED, 2 STREAMING, 3 LOST |
| 3 | u8 | a_ok_mask: bit i = jari i+1 sehat |
| 4 | u8 | play_queue (sisa item) |
| 5 | u8 | volume |
| 6 | u16 | mtu |
| 8 | u32 | uptime_s |
| 12 | u32 | frames_lost_a (frame hilang A→B pada stream aktif) |
| 16 | u32 | frames_dropped_b (frame dibuang B karena BLE macet, kumulatif, dua sumber) |
| 20 | u32 | audio_overruns (chunk audio dibuang B, kumulatif) |
| 24 | u16 | a_tx_drop |
| 26 | u8 | stream_id |
| 27 | i8 | rssi_a (dBm) |
| 28 | u8 | b_ok_mask: bit i = sensor lokal B jari i+1 sehat |

**HELLO (15 B)**: `proto_ver u8, fw_major u8, fw_minor u8, caps u16 (1 sensor, 2 mic, 4 OLED, 8 DFPlayer, 16 PLAY_TEXT, 32 sensor lokal B, 64 jam), sensor_rate_hz u16 (=100), audio_rate_hz u16 (=16000), frames_per_note u8 (=2), chunk_ms u8 (=20), max_playlist u8 (=32), max_text u8 (=160), vocab_count u16`.

**Kode EVENT**

| code | Nama | a | b |
|---|---|---|---|
| 1 | BTN_REQUEST_STOP | 1 = rec gesture, 2 = rec voice | – |
| 2 | MODE_CHANGED | mode baru | – |
| 3 | STREAM_CHANGED | bit0 sensor, bit1 mic, bit2 rec gesture, bit3 rec voice | – |
| 4 | LINK_A | status link A | – |
| 5 | PLAY_STARTED | – | id |
| 6 | PLAY_DONE | 0 selesai, 1 dihentikan | – |
| 7 | PLAY_ERROR | 1 tidak mulai (file hilang?), 2 timeout, 3 error DFPlayer | id |
| 8 | PLAY_UNKNOWN | jumlah kata tidak dikenal | – |
| 9 | MIC_MUTE | 1 di-mute, 0 aktif | – |
| 10 | ERROR | 1 = Device A tidak merespons START | – |
| 11 | SYNC | 1 = awal A dan B selaras presisi, 0 = tidak presisi (ada retry/RTT besar), 2 = hanya B | RTT START ke A dalam satuan 10 µs |

`BTN_REQUEST_STOP` berarti pengguna menekan tombol 2 di perangkat saat recording. **Aplikasi memutuskan** apakah menghentikan sesi. B tidak berhenti sendiri.

## 4. Data sensor (karakteristik SENSOR)

Ada **dua sumber** sensor, masing-masing 5 MPU6050 (satu tangan): **A** = Device A (lewat ESP-NOW) dan **B** = sensor lokal Device B. Keduanya memakai karakteristik yang sama; field `source` membedakannya. Satu notifikasi = **2 frame** (10 ms per frame):

```
[source u8][stream_id u8][flags u8][n_frames u8][ok_mask u8][frame_index u32][dropped_b u16]   ← 11 B
n_frames × 60 B: jari 1..5 (jempol..kelingking), tiap jari: ax, ay, az, gx, gy, gz (int16 mentah)
```

- `source`: 0 = Device A, 1 = sensor lokal B. Aplikasi menentukan sendiri tangan mana (kiri/kanan) yang dipakai A dan B, lalu menyimpannya di metadata.
- **Waktu** frame ke-k pada paket = `(frame_index + k) / 100` detik sejak awal stream. Gunakan ini sebagai timestamp, bukan jam kedatangan BLE.
- **Penyelarasan dua sumber.** Kedua sumber memakai **`stream_id` yang sama** dan `frame_index` mulai dari 0 pada saat yang hampir sama. B menjadwalkan frame 0 miliknya pada saat A memulai sampling (diperkirakan dari RTT perintah START). Frame dengan `frame_index` sama dari A dan B dapat digabung sebagai satu sampel 10 sensor. Ketidakselarasan awal sebanding dengan RTT/2 (biasanya beberapa ms, di bawah 1 frame) dan dilaporkan lewat event **SYNC** (`a = 1` presisi, `a = 0` tidak presisi). Simpan nilai ini di metadata sesi. Setelah itu kedua sumber berjalan di kristal masing-masing; selama durasi gesture (detik sampai menit) drift diperkirakan jauh di bawah satu frame, tetapi **belum diukur**.
- Skala (konfigurasi yang sama di A dan B): akselerometer ±4 g → **8192 LSB/g**; giroskop ±500 °/s → **65,5 LSB/(°/s)**. Simpan nilai mentah (int16) dan skala di metadata sesi.
- `ok_mask`: bit i = jari i+1 valid di **semua** frame paket. Nilai jari yang tidak valid dikirim 0 (bukan nilai lama).
- `flags`: `0x01` ada sensor bermasalah, `0x02` Device A mencatat kegagalan kirim (hanya sumber A), `0x04` paket parsial, `0x08` **gap**: frame hilang sebelum paket ini, `0x10` paket pertama stream.
- **Deteksi kehilangan di aplikasi**: lacak `frame_index` **per sumber**; selisih dari `frame_index_sebelumnya + n_frames` = frame hilang (jangan diinterpolasi diam-diam; tulis baris dengan flag gap). `dropped_b` memberi tahu frame sumber itu yang dibuang B karena BLE macet.
- `stream_id` naik setiap `SENSOR_START`, juga saat B memulai ulang stream otomatis setelah Device A reboot (kedua sumber ikut mulai ulang agar tetap selaras). Perubahan `stream_id` berarti `frame_index` mulai dari 0 lagi: akhiri segmen lama, mulai segmen baru.
- Dari STATUS atau EVENT_LINK_A (LOST) aplikasi mengetahui link A putus. Sensor lokal B tidak bergantung pada link A; jika `sources` = B saja, link A tidak relevan.

Rekomendasi penyimpanan dataset: CSV per sesi (1 baris per frame per sumber atau digabung per `frame_index`; kolom `source, frame_index, t, f1_ax … f5_gz, ok_mask, flags`) + JSON metadata (session_id, label, rate 100 Hz, skala, versi firmware, `stream_id`, pemetaan tangan↔sumber, hasil SYNC, ringkasan kualitas per sumber: frame diharapkan vs diterima, jumlah gap, gap terpanjang, `dropped_b`). Ukuran: ±2,4 MB/menit untuk dua tangan sebagai CSV.

## 5. Audio mikrofon (karakteristik AUDIO)

Format sumber: **16 kHz, 16 bit, mono**, dikompres **IMA-ADPCM 4 bit**. Satu chunk = 20 ms = 320 sampel:

```
[seq u16][flags u8][step_index u8][predictor i16]   ← 6 B (status dekoder AWAL chunk)
160 B data ADPCM (320 nibble)                        ← tidak ada jika flag MUTED
```

- `seq` naik 1 per chunk. Loncatan `seq` = chunk hilang (boleh diisi hening). `seq` mulai dari 0 setiap `MIC_START`.
- Flags: `0x01` MUTED (mic dibisukan karena speaker aktif: chunk tanpa data, anggap **hening 20 ms**; jangan kirim ke STT), `0x02` OVERRUN (ada chunk dibuang di B sebelum ini), `0x04` CLIPPED (terlalu keras), `0x08` chunk pertama.
- **Setiap chunk berdiri sendiri**: dekoder diinisialisasi dari `predictor` dan `step_index` di header, jadi kehilangan satu chunk tidak merusak chunk berikutnya.
- Urutan nibble: sampel ke-0 di **nibble rendah** byte, sampel ke-1 di nibble tinggi (urutan WAV IMA).

### Dekoder

```
STEP[89] = 7,8,9,10,11,12,13,14,16,17,19,21,23,25,28,31,34,37,41,45,50,55,60,66,73,80,88,97,107,118,
           130,143,157,173,190,209,230,253,279,307,337,371,408,449,494,544,598,658,724,796,876,963,
           1060,1166,1282,1411,1552,1707,1878,2066,2272,2499,2749,3024,3327,3660,4026,4428,4871,5358,
           5894,6484,7132,7845,8630,9493,10442,11487,12635,13899,15289,16818,18500,20350,22385,24623,
           27086,29794,32767
INDEX_ADJ[8] = -1,-1,-1,-1,2,4,6,8

decode(code):                      // code 0..15
  step   = STEP[index]
  vpdiff = step>>3; if (code&4) vpdiff+=step; if (code&2) vpdiff+=step>>1; if (code&1) vpdiff+=step>>2
  predictor += (code&8) ? -vpdiff : +vpdiff; clamp ke [-32768, 32767]
  index = clamp(index + INDEX_ADJ[code&7], 0, 88)
  return predictor
```

### Vektor uji (untuk memvalidasi dekoder tanpa perangkat)

Sudah dicocokkan dengan implementasi referensi (`audioop` Python) pada 5 jenis sinyal.

Chunk A (16 sampel). Status awal: predictor = 0, index = 0.
`70 77 77 87 BE CB 33 22` → `0 11 41 104 240 533 1164 1074 5 -1014 -1941 -3024 -2005 -1078 -477 70`
(status akhir: predictor = 70, index = 49)

Chunk B (lanjutan). Status awal: predictor = 70, index = 49.
`22 A2 AC BB 3C 43 33 BC` → `567 1019 1430 1057 445 34 -488 -964 -1519 -997 -521 34 556 1032 477 -45`

Hasil dekode PCM 16 kHz mono dapat langsung dibungkus WAV dan dikirim ke layanan STT.

## 6. Alur penggunaan

**Gesture Recording**: `SET_MODE(1)` → `SENSOR_START(flags=1, sources=3)` → terima event SYNC lalu SENSOR dari dua sumber (simpan mentah) → pengguna menekan Stop → `SENSOR_STOP` → beri label, simpan sesi. Selama recording, B mengunci tombol 1 dan OLED menampilkan **REC**; jika link A putus OLED menampilkan **LOST** dan app menerima `EV_LINK_A`.

**Gesture Translation**: `SET_MODE(1)` → `SENSOR_START(0)` → app mengklasifikasi → teks → TTS atau pemetaan ke ID → `PLAY_TEXT` / `PLAY_IDS` (lihat §8).

**Voice Translation**: `SET_MODE(2)` → `MIC_START(0)` → dekode ADPCM → STT online → `DISPLAY_TEXT` (tampil di OLED). Teks panjang dipecah menjadi beberapa `DISPLAY_TEXT` (`flags` bit0 = 1 untuk lanjutan).

**Voice Recording**: `SET_MODE(2)` → `MIC_START(1)` → simpan chunk (urut `seq`, isi hening untuk chunk hilang/MUTED) → `MIC_STOP`. Pemutaran ulang di aplikasi.

**Simultaneous**: `SET_MODE(3)`, lalu `SENSOR_START` dan `MIC_START` bersamaan. Saat DFPlayer memutar, mic otomatis di-mute (+300 ms sesudahnya) untuk mencegah gema.

## 6A. Jam dan sinkronisasi waktu

Saat idle (mode 0) Device B berfungsi sebagai **jam**. **Aplikasi adalah satu-satunya sumber waktu**; perangkat tidak punya menu pengaturan jam.

**Kewajiban aplikasi**
- Kirim `SET_TIME` **segera setelah HELLO** pada setiap koneksi, lalu ulangi kira-kira tiap jam (mengoreksi drift kristal dan perubahan DST). Susun paket sesaat sebelum menulis agar `epoch` dan `ms` segar.
- Payload (8 B, little-endian): `epoch_utc_s u32` (detik sejak 1970 UTC), `ms u16` (0..999), `tz_offset_min i16` (offset zona waktu **lokal ponsel saat ini** terhadap UTC, menit, termasuk DST; rentang −720..+840).
- Android (contoh): `now = System.currentTimeMillis(); epoch = now / 1000; ms = now % 1000; tz = TimeZone.getDefault().getOffset(now) / 60000`.
- Vektor uji (tulis ke COMMAND, mis. lewat nRF Connect; `seq` = 01): epoch 1700000000, ms 250, WIB (+420 menit): `05 01 00 F1 53 65 FA 00 A4 01` → perangkat menampilkan Rabu, 15 Nov 2023 05:13:20.
- Rentang epoch yang diterima: 2020-01-01 sampai 2099-12-31. Di luar itu ACK `BAD_PARAM`.

**Perilaku perangkat**
- Akurasi: waktu dicatat saat paket diterima di callback BLE (bukan saat diproses task), sehingga galat utama adalah jeda transmisi BLE (≤ satu interval koneksi, 15–30 ms) ditambah jeda di sisi aplikasi. Setelah sinkron, jam berjalan dari timer internal walau aplikasi terputus. Drift timer belum diukur; sinkron ulang berkala menanganinya.
- **Belum sinkron**: layar jam menampilkan `--:--` dan "BELUM SINKRON, Buka aplikasi Signova". Tidak ada cara mengatur jam manual.
- Waktu **tidak disimpan** saat daya mati: setelah restart jam kembali belum sinkron sampai aplikasi terhubung lagi (tidak ada baterai RTC).
- Status sinkron dilaporkan di `STATUS` (flags bit6). Log Serial `[CLOCK]` mencatat besar koreksi tiap sinkron ulang.

**Mode, tombol, dan jam (yang perlu diketahui aplikasi)**
- Perangkat **boot di mode 0 (jam)**. Tombol 1 (pendek) menggilir **JAM → GESTURE → VOICE → JAM** (dari BOTH kembali ke JAM), dengan atau tanpa ponsel. Setiap perubahan mode, termasuk lewat tombol, mengirim `EV_MODE_CHANGED`; aplikasi harus mengikuti event itu dan mengirim `SET_MODE` sebelum `SENSOR_START`/`MIC_START` jika mode tidak sesuai (jawaban `BAD_STATE`).
- **Tanpa ponsel** dan tanpa aktivitas selama 45 detik (`CLOCK_IDLE_RETURN_MS`), perangkat kembali ke jam sendiri. **Dengan ponsel**, mode tidak berubah otomatis: aplikasi yang menentukan.
- `DISPLAY_TEXT` yang diterima saat mode jam muncul sebagai banner selama 8 detik di atas wajah jam.

## 7. Anggaran throughput (perkiraan perancangan)

Dua sumber sensor ±13 KB/s (100 notifikasi/s) + audio ±8,3 KB/s (50 notifikasi/s) ≈ 170 kbps dan ±150 notifikasi/s saat semuanya aktif (satu tangan: ±100 notifikasi/s). Kapasitas nyata bergantung pada ponsel dan interval koneksi dan **belum diukur**; 150 notifikasi/s pada interval 15–30 ms berarti beberapa notifikasi per connection event, dan ini risiko throughput terbesar. Jika kurang, opsi yang sudah disiapkan: naikkan `LOCAL_FRAMES_PER_NOTE` dan frame per paket A ke 3 (butuh MTU ≥ 200), atau gunakan satu tangan. Saat BLE macet, B membuang data terlama dan melaporkannya (`dropped_b`, `OVERRUN`, `audio_overruns`), tidak pernah diam-diam. Prioritas kirim: EVENT > SENSOR > AUDIO.

## 8. Audio keluaran (DFPlayer) dan vocabulary

DFPlayer hanya memutar file yang sudah ada di microSD: `/MP3/0001.mp3`, `/MP3/0002.mp3`, … ID (1..9999) = nomor file. Sumber kebenaran pemetaan: `tools/vocabulary.csv` (`id,text,filename,category,duration_ms`).

- `PLAY_IDS`: aplikasi memetakan sendiri kata → ID (dari CSV yang sama).
- `PLAY_TEXT`: firmware menormalkan teks (huruf kecil, hanya huruf/angka, selain itu pemisah), lalu mencocokkan **frasa terpanjang lebih dulu** (mis. "selamat pagi" mengalahkan "selamat"). Kata yang tidak dikenal dilewati dan dilaporkan lewat `EV_PLAY_UNKNOWN`. Jika tidak satu pun dikenal: ACK `BAD_PARAM`.
- Antrean 32 item. Jika file tidak ada: item dilewati, `EV_PLAY_ERROR`, dan antrean berlanjut.
- Kosakata tertutup: hanya yang direkam yang dapat diucapkan. Sediakan file frasa utuh untuk kalimat umum dan file huruf/angka sebagai cadangan.
