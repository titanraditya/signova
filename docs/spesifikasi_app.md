# Spesifikasi App Signova (draf 1, 2026-12-08)

App Android (Flutter) yang menerjemahkan isyarat BISINDO dari **glove IMU** menjadi teks dan suara,
dan menampilkan ucapan lawan bicara sebagai teks. Konsep alur mengambil dari demo signova-id.web.app
(Speak / Confirm / Hold, kamus, papan komunikasi), disesuaikan dengan pipeline glove proyek ini.

> Status: **draf untuk dikoreksi**. Bagian bertanda **[?]** = keputusan terbuka (lihat §9).

---

## 1. Ruang lingkup

| Masuk | Tidak masuk (sekarang) |
|---|---|
| Android 10+ (HP), Flutter | iPhone, web, desktop |
| Glove kanan (6 IMU) via BLE; glove kiri menyusul | Kamera / WiLoR (tetap di laptop, `realtime.py`) |
| Mode huruf, kata, otomatis (wasit) | Melatih ulang model di HP |
| Speak / Confirm / Hold + TTS | Akun / login / sinkron cloud |
| Suara lawan bicara → teks (mic HP) | Gelang terpisah (OLED, speaker) seperti demo |
| Kamus & latihan, papan komunikasi, riwayat | |
| Sumber data **replay** & **glove tiruan** (sebelum glove jadi) | |

Semua pemrosesan **offline di HP**. Model = file ONNX dari `signova/export_onnx.py`.

---

## 2. Arsitektur singkat

```
Sumber data ──► Pengolah frame ──► Pengenal huruf ─┐
(BLE glove /     (kalibrasi,        Pengenal kata ──┼─► Wasit ──► Speak/Confirm/Hold ──► Layar + TTS
 replay CSV /     q_rel, gyro,                      │   (mode otomatis)
 glove tiruan)    acc, 50 Hz)                       │
                                    (mode manual: hanya satu pengenal aktif)
```

- **Sumber data** satu antarmuka: `Stream<Frame>` 50 Hz (`t`, `q (6|12,4)`, `gyro`, `acc`).
  Ganti sumber tanpa mengubah lapisan lain.
- **Pengolah frame, pengenal, wasit** = port Dart dari `signova/realtime.py`. Python tetap acuan;
  uji kesetaraan: CSV sama → urutan keluaran (label, waktu, keyakinan) sama.
- **Speak/Confirm/Hold** = lapisan baru di atas wasit (§5), tidak mengubah wasit.
- Semua angka ambang ada di **file konfigurasi** (bisa diubah tanpa build ulang), karena akan disetel
  ulang dari data glove (Fase 5).

---

## 3. Daftar layar

Navigasi bawah: **Bicara · Papan · Kamus · Riwayat · Lainnya**. Status glove selalu tampak di
bilah atas (titik hijau/kuning/merah + baterai).

### 3.1 Pertama kali dibuka (onboarding)
1. Penjelasan singkat app (3 kartu, bisa dilewati).
2. **Persetujuan data**: simpan rekaman sensor dari koreksi untuk personalisasi? (default: tidak).
   Bisa diubah kapan saja di Pengaturan.
3. Izin Android: Bluetooth, mikrofon, notifikasi (untuk layanan latar depan).
4. → Hubungkan glove (3.2), atau "Coba tanpa glove" (sumber replay/tiruan).

### 3.2 Hubungkan glove
- Pindai BLE, daftar glove terdekat (nama + kekuatan sinyal). Glove yang pernah dipakai tersambung otomatis.
- Setelah tersambung: **status per sensor** (palm, jempol, telunjuk, tengah, manis, kelingking)
  = ok / tidak terbaca, laju data (target 50 Hz), frame hilang (%), baterai.
- Slot glove kiri (abu-abu sampai ada).
- Tombol: Lanjut ke kalibrasi.

### 3.3 Kalibrasi
- Gambar pose: tangan datar, telapak ke bawah, jari lurus ke depan (pose kalibrasi kontrak).
- Hitung mundur 3 s → rekam 2 s → cek: tangan cukup diam (gyro rendah) dan semua sensor terbaca.
  Gagal → minta ulang dengan alasan ("tangan bergerak", "sensor jempol tidak terbaca").
- Simpan offset per sesi. Kalibrasi ulang bisa dari bilah atas kapan saja.
- App mengingatkan kalibrasi ulang bila sesi sudah lama **[?] berapa menit** (drift yaw MPU6050).

### 3.4 Bicara (layar utama)

```
┌─────────────────────────────────────┐
│ ● Glove kanan 82%   ⟲ Kalibrasi     │
│ [ Huruf ] [ Kata ] [●Otomatis ]     │  ← pilih mode
├─────────────────────────────────────┤
│  Saya  makan  ┆  B U _              │  ← transkrip: kata selesai + ejaan berjalan
│                                     │
│  ┌───────────────────────────────┐  │
│  │  MAKAN?            71%        │  │  ← kartu Confirm (hanya saat perlu)
│  │  [  YA  ]  [ TIDAK → MINUM ]  │  │
│  └───────────────────────────────┘  │
│  (tidak yakin — ulangi?)            │  ← Hold, samar
├─────────────────────────────────────┤
│ 🎤 Lawan bicara: "Mau makan apa?"   │  ← teks dari suara lawan bicara
│ [ 🎤 Dengarkan ]   [ 🔊 Ulang ]  [⌫] │
└─────────────────────────────────────┘
```

- **Mode**: Huruf / Kata / Otomatis (default Otomatis **[?]**). Mode manual = hanya satu model aktif.
- **Transkrip**: setiap keluaran tampil untuk pengguna (termasuk yang Hold, samar). Hasil yang
  diucapkan ditandai 🔊.
- **Kartu Confirm**: lihat §5. YA → diucapkan; TIDAK → kandidat berikutnya; diam > batas waktu → Hold.
- **Lawan bicara**: ketuk "Dengarkan" → speech-to-text Bahasa Indonesia (pengenal suara Android lewat
  `speech_to_text`) → kata yang terdengar tampil langsung, kalimat masuk ke chat setelah lawan bicara diam
  ±4 s atau tombol "Selesai". Getar HP saat teks masuk (bisa dimatikan). Suara TTS app dihentikan dulu agar
  tidak ikut tertranskrip. Tanpa pengenal / gagal → pesan + "Ketik" (juga: tekan lama "Dengarkan").
  Pengaturan "Dengarkan hanya offline" = pengenalan di HP (perlu paket bahasa Indonesia offline).
- **Tombol**: ulang ucapan terakhir, hapus kata terakhir, bersihkan transkrip.
- **Mode lebar / tampilkan ke lawan bicara**: putar teks 180° di separuh layar atas (HP diletakkan di meja) **[?]**.
- Mode pengembang (Pengaturan): tampilkan 3 kandidat teratas + keyakinan, status wasit, sudut tekuk jari.

### 3.5 Papan komunikasi
- Kotak frasa cepat ("Terima kasih", "Tolong ulangi", "Saya Tuli", "Di mana toilet?" …), ketuk → diucapkan.
- Hanya frasa yang punya rekaman di jam (daftar audio, §7.1); pengguna bisa menyembunyikan, menambah kembali,
  dan mengurutkan, tetapi tidak mengetik frasa bebas. Berguna saat glove belum tersambung.

### 3.6 Kamus & latihan
- Daftar kata & huruf yang **dikenali model** (64 kata + 26 huruf), cari, filter kategori.
- Detail: video/animasi acuan **[?] sumber video & izin**, catatan bentuk tangan, satu/dua tangan, skor latihan.
- **Latihan**: "Latihan" → Mulai → pengguna berisyarat → app menampilkan apa yang terbaca + keyakinan
  ("Terbaca: Makan 88%" atau "Terbaca: Belajar, coba lagi"); keluaran pertama dalam 8 s menentukan.
  Pengenal percakapan dijeda selama layar latihan terbuka; latihan memakai pengenal huruf atau kata saja
  (sesuai isyarat). Sumber: **Glove** (M5), **Contoh** = klip replay isyarat itu (data latih; hanya kata WL
  & huruf CAPSI) sebagai contoh peragaan yang dikenali, **Simulasi** = pilih hasil benar/salah.
  Skor per isyarat ("3 dari 4 benar") tersimpan di HP. Hasil latihan (dengan persetujuan) ikut menjadi
  data personalisasi (M5/M6, butuh rekaman sensor).

### 3.7 Riwayat
- Daftar sesi percakapan (waktu, transkrip, jumlah koreksi). Sesi = dari layar Bicara kosong sampai
  "Percakapan baru"; tersimpan otomatis tiap perubahan (maks. 100 sesi, yang tertua dibuang).
- Buka sesi (baca saja), salin teks, hapus per sesi / hapus semua (termasuk rekaman koreksi, M5).
- **Ekspor data personalisasi** (ZIP berisi CSV skema proyek + label) untuk dilatih ulang di laptop.

### 3.8 Lainnya / Pengaturan
- Suara TTS (pilihan suara, kecepatan), ukuran teks, kontras tinggi, getar.
- Ambang Speak / Confirm, batas waktu Confirm (untuk penyetelan; default dari konfigurasi).
- Sumber data: Glove BLE / Replay CSV / Glove tiruan (mode pengembang).
- **Rekam sesi** mentah (CSV skema proyek) untuk analisis/penyetelan di laptop.
- Model terpasang (versi ONNX, tanggal), impor model baru (hasil personalisasi).
- Persetujuan data, tentang app.

---

## 4. Alur utama

### 4.1 Mulai sesi
```
Buka app ─► glove tersambung? ──tidak──► layar Hubungkan glove
               │ya
               ▼
         kalibrasi sesi ini sudah ada? ──tidak──► Kalibrasi
               │ya
               ▼
            Bicara
```

### 4.2 Pengenalan (per frame 50 Hz)
1. Frame masuk → quaternion relatif + kalibrasi → gyro/acc palm.
2. Mode Huruf: pengenal huruf (tunggu tangan diam 0,3 s → pose rata-rata → MLP).
   Mode Kata: pengenal kata (segmen gerak → model kata).
   Mode Otomatis: keduanya → wasit (tahan 0,7 s, mode eja, aturan huruf vs kata).
3. Keluaran (label, keyakinan, kandidat 2–3) → lapisan Speak/Confirm/Hold (§5).

### 4.3 Mengeja
**Bawaan sejak 2026-12-17 (permintaan user): "Ucapkan huruf langsung"** (Pengaturan › Suara, bisa dimatikan).
- Huruf tampil di baris ejaan dan **langsung diucapkan** satu per satu (diantrekan: huruf cepat berikutnya tidak
  memotong suara huruf sebelumnya; di jam = PLAY dengan `append`). **Tanpa** kartu Confirm per huruf.
  Huruf ragu (< ambang Confirm, tingkat Hold) hanya tampil, tidak diucapkan.
- Ejaan selesai bila jeda > 2 s (atau mulai isyarat kata, atau tombol Selesai) → kata dicatat di transkrip
  **tanpa diucapkan ulang**; kata yang memuat huruf ragu dicatat sebagai Hold (tidak diulang oleh "ulangi").

Bila dimatikan (cara lama):
- Huruf tampil langsung di baris ejaan, **tidak** diucapkan dan **tidak** dikonfirmasi per huruf.
- Ejaan selesai bila jeda > 2 s (atau mulai isyarat kata) → seluruh kata dinilai sekali:
  semua huruf ≥ ambang Speak → diucapkan; ada huruf ragu → kartu Confirm untuk kata utuh
  (TIDAK → pengguna mengedit/mengulang huruf yang ragu, ditandai).

### 4.4 Glove terputus
- Banner merah "Glove terputus — menyambung ulang…", coba sambung ulang otomatis.
- Pengenal di-reset (segmen yang sedang berjalan dibuang). Kalibrasi tetap dipakai bila tersambung
  kembali < **[?] 1 menit**, selebihnya minta kalibrasi ulang.

### 4.5 Berjalan di latar belakang
- Saat sesi Bicara aktif, app menjalankan **layanan latar depan** (notifikasi tetap) supaya BLE,
  pengenalan dan TTS tetap jalan saat layar mati.

### 4.6 Personalisasi (tahap awal)
```
Confirm YA/TIDAK, Latihan ─► (dengan persetujuan) simpan potongan sensor + label di HP
      ─► Ekspor ZIP ─► laptop: train.py --mode finetune ─► export_onnx ─► impor model ke app
```
Personalisasi langsung di HP (mis. contoh pengguna sebagai acuan tambahan) = tahap berikutnya **[?]**.

---

## 5. Speak / Confirm / Hold

| Keyakinan keluaran (dari wasit) | Tindakan |
|---|---|
| ≥ `speak` (awal 0,85) | **Speak**: tampil + langsung diucapkan |
| ≥ `confirm` (awal 0,60) | **Confirm**: kartu YA / TIDAK |
| di bawahnya | **Hold**: tampil samar, tidak diucapkan |

- **TIDAK** → kandidat berikutnya (peringkat 2, lalu 3); setelah 3 kandidat → Hold.
- **Batas waktu Confirm** (4 s) → Hold. Waktu berhenti selama pengguna mengetik koreksi ejaan ("Ubah ejaan").
- **Isyarat baru dikenali saat kartu terbuka** (kata atau huruf) → kartu jadi Hold, keluaran baru diproses
  (pengguna sudah lanjut). Satu kartu pada satu waktu, tanpa antrean.
- **Tangan meraih HP**: glove ikut bergerak saat menekan YA / BUKAN. Keluaran yang gerakannya berada antara
  1,5 s sebelum dan 0,5 s sesudah sentuhan di kartu dibuang (`RecognitionEngine.touchBeforeS/AfterS`;
  angka awal, disetel dengan glove).
- Selisih juara 1–2 tidak dipakai: keyakinan = softmax, jadi juara 1 ≥ 0,85 berarti juara 2 ≤ 0,15
  (selisih ≥ 0,7); aturan selisih tidak pernah berpengaruh di atas ambang `speak`.
- Ejaan: huruf terakhir bisa dihapus dan ejaan bisa diselesaikan langsung dari gelembung ejaan;
  ejaan yang ditanyakan bisa diketik ulang di kartu (dihitung sebagai koreksi).
- Angka ambang **bukan final**: model jaringan saraf sering terlalu yakin. Fase 5 mengukur dari data glove
  pada keyakinan berapa hasilnya benar ±95%, lalu menyetel `speak` / `confirm`.

---

## 6. Data & penyimpanan (lokal)

- Pengaturan, frasa papan, riwayat transkrip → database lokal.
- Rekaman sensor (sesi mentah, contoh personalisasi) → CSV **skema proyek** (`source=glove`), agar
  langsung terbaca pipeline Python.
- Tidak ada data keluar dari HP kecuali pengguna mengekspor sendiri.

---

## 7. Koneksi glove / jam (protokol BLE v1, disetujui 2026-12-14)

- **Dua jam, dua koneksi BLE** (`Signova-R` kanan, `Signova-L` kiri), keduanya langsung ke HP. Rincian lengkap:
  `firmware/signova_watch/README.md` §6–7 dan `protocol.h`.
- FRAME notify 50 Hz, 70 byte: `seq · t_us · 6 × quaternion absolut (i16 /16384) · gyro palm (/500 rad/s) ·
  acc palm (/100 m/s², termasuk gravitasi) · ok_mask · flags`. MTU ≥ 73 (minta 247), interval koneksi 7,5–15 ms.
  Kalibrasi pose, q_rel, pengurangan gravitasi, pencerminan tangan kiri dilakukan di app (sama seperti `recorder.py`).
  `seq` untuk mendeteksi frame hilang (di-slerp); dua jam diselaraskan lewat `PING`/`t_us`.
- Jam kanan: event tombol (B1 = YA, B2 = BUKAN, tahan B1 = kalibrasi pose, tahan B2 = jeda), teks ke OLED,
  putar ID audio DFPlayer.
- **Serial USB** (format kontrak Fase 4) tetap untuk perekam di laptop.

### 7.0 Implementasi di app (M5 bagian 1, 2026-12-16)
- `app/lib/watch/`: `protocol.dart` (port `signova/watch.py`), `pose_calibration.dart` + `watch_stream.dart` (port
  `PoseCalibration` + `realtime.GloveStream`: heading tiap sensor diselaraskan ke palm, pelacak drift heading, jam kiri
  dicermin, waktu dari `seq`), `watch_connection.dart` (satu jam: HELLO → cek protokol & sisi → SET_TIME → STREAM_START,
  ACK per perintah, sambung ulang otomatis tiap 3 s; kalibrasi pose dipertahankan bila putus < 1 menit),
  `glove_hub.dart` (dua jam; frame kanan membawa pose kiri terakhir bila segar < 0,25 s, seperti `GloveSource`;
  `BleWatchAudio` = DFPlayer), `ble_fbp.dart` (`flutter_blue_plus` **1.36.8**, BSD-3; versi 2.x butuh lisensi komersial
  untuk penggunaan berbayar).
- Kalibrasi pose otomatis 2 s setelah data mengalir (tahan tangan datar 1,5 s); ulang lewat tombol layar Glove atau
  **tahan B1**. Kalibrasi baru → pengenal dimulai ulang.
- Penyelarasan dua jam memakai waktu tiba di HP (sama dengan alat Python), **bukan** PING/`t_us`; frame kiri yang hilang
  tidak di-slerp. Cukup selama BLE tidak tersendat; PING bisa ditambah bila perlu.
- Model huruf: jam kanan saja → `letters_one10_glove` (fine-tune glove) bila ada, kalau tidak `letters_one10`; dua jam →
  `letters_two26_glove` bila ada, kalau tidak `letters_two26`; replay/tiruan selalu model video. Ekspor setelah fine-tune:
  `.venv/bin/python -m signova.export_onnx --letters-only --check` → `tools/export_app_assets.py` (menyalin `*_glove` yang ada,
  menghapus yang sudah tidak ada) → build app. Layar Glove menampilkan model huruf yang dipakai.
- Tombol jam kanan: B1 = YA, B2 = BUKAN (tanpa penjaga "tangan meraih HP"), tahan B1 = kalibrasi pose kedua jam,
  tahan B2 = jeda/lanjut. OLED menampilkan kartu Confirm yang terbuka ("MAKAN?" + petunjuk B1/B2).
- Jam yang pernah tersambung disimpan (id Bluetooth) dan disambung lagi saat app dibuka, tanpa pindai.
- Test kesetaraan: `tools/export_watch_fixtures.py` (sesi sintetis kanan & kiri → byte FramePkt → `GloveStream` Python)
  → `app/test/fixtures/watch/` (sintetis, boleh di-commit); Dart sama sampai 5e-14. Jam tiruan ala firmware
  `app/test/fake_watch.dart` menguji sambungan, sambung ulang, audio, tombol, OLED tanpa radio.
- Belum: layanan latar depan (BLE tetap jalan saat layar mati), rekam sesi, uji dengan jam asli.

### 7.1 Suara: jam dulu, HP cadangan (2026-12-15)
- Semua yang diucapkan app diputar di **speaker jam kanan** (DFPlayer, `MP3/NNNN.mp3`). TTS HP hanya dipakai
  bila jam tidak tersambung, file gagal diputar, atau teks tidak ada di daftar.
- Daftar audio tetap: `app/assets/config/audio_catalog.json` (dibuat `tools/audio_catalog.py build`, daftar isi kartu SD
  `docs/daftar_audio_jam.csv`): kata 0001–0099, huruf A–Z 0101–0126, frasa papan 0201+. Nomor yang sudah dipakai
  tidak pernah diubah.
- Kata hasil ejaan diputar huruf per huruf (kecuali sama dengan kata/frasa yang punya file). "Ubah ejaan" hanya huruf A–Z.

---

## 8. Tahap pengerjaan

| Tahap | Isi | Butuh glove? |
|---|---|---|
| M0 ✅ | Kerangka Flutter, navigasi, layar statis, papan komunikasi, TTS (+ Speak/Confirm/Hold dengan simulasi) | Tidak |
| M1 ✅ | ONNX di Flutter (cek hasil sama dengan Python) + sumber replay CSV (dicek user di HP 2026-12-08) | Tidak |
| M2 ✅ | Port pengenal huruf, kata, wasit ke Dart + **uji kesetaraan** dengan `realtime.py` (dicoba user di HP 2026-12-08) | Tidak |
| M3 ✅* | Speak/Confirm/Hold, transkrip, mode ejaan, riwayat (*belum dicoba di HP) | Tidak |
| M4 ✅* | Speech-to-text lawan bicara, kamus & latihan (dengan sumber tiruan) (*belum dicoba di HP) | Tidak |
| M5 ½ | BLE kedua jam, kalibrasi pose, tombol, OLED, suara DFPlayer ✅* (*belum dicoba dengan jam asli); layanan latar depan, rekam sesi belum | **Ya** (Fase 4) |
| M6 | Setel ambang dari data glove, personalisasi (ekspor → fine-tune → impor) | **Ya** (Fase 5) |

---

## 9. Keputusan terbuka

1. ~~Mode default~~ → **Otomatis** (disetujui 2026-12-08).
2. ~~Selisih juara 1–2~~ → **keyakinan saja** (selisih tak berpengaruh dengan softmax, lihat §5).
3. ~~Batas waktu / kandidat~~ → **4 s, 3 kandidat** (disetujui 2026-12-08; bisa diubah di Pengaturan).
4. Pengingat kalibrasi ulang setelah berapa menit; batas sambung ulang tanpa kalibrasi (usulan 1 menit).
5. Sumber video kamus dan izinnya (CAPSI / WL-BISINDO / 40 Kata / rekam sendiri). Isi kamus mengikuti
   varian isyarat pengguna (ada beda daerah, mis. Saya, Makan).
6. Tampilan "putar ke lawan bicara" (HP di meja) perlu atau tidak.
7. Speech-to-text: boleh memakai layanan Google (butuh internet untuk sebagian HP) atau harus offline?
   Sementara (M4): bawaan = pengenal Android apa adanya (bisa online), pilihan "hanya offline" di Pengaturan.
8. Personalisasi di HP: cukup lewat laptop dulu, atau perlu versi di HP sejak awal?
9. ~~Format paket BLE~~ → protokol v1 firmware jam (§7, 2026-12-14).
