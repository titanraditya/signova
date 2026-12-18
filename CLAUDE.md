# Signova SLR — Pengenalan Kata BISINDO dari Glove IMU

## Tujuan
Mengenali **kata BISINDO** dari glove berisi **6 IMU MPU6050** per tangan.
Strategi: model di-**pretrain dengan "IMU virtual"** yang diturunkan dari video
(dataset WL-BISINDO), lalu di-**fine-tune dengan data glove asli**.
Saat dipakai, alat **hanya membaca IMU** (tanpa kamera).

Pipeline:
```
TRAINING:  video → landmark 3D → IMU virtual ─┐
                                              ├→ model GRU/1D-CNN
           glove asli → fitur IMU ────────────┘
RUNTIME:   glove → quaternion → quaternion relatif → model → kata
```

---

## KONTRAK DESAIN (acuan semua kode — JANGAN diubah tanpa persetujuan user)

> Bagian bertanda `TODO(user)` harus dikonfirmasi user sesuai pemasangan fisik.
> Jika ada keraguan soal konvensi, TANYA user, jangan menebak.

### Sensor (tangan dominan dulu = kanan; tangan kiri menyusul)
| ID  | Lokasi                       | Segmen MediaPipe (titik → titik) |
|-----|------------------------------|----------------------------------|
| `palm`   | Punggung tangan (referensi) | frame dari titik 0, 5, 17   |
| `thumb`  | Jempol, ruas proksimal       | 2 → 3                            |
| `index`  | Telunjuk, ruas tengah        | 6 → 7                            |
| `middle` | Jari tengah, ruas tengah     | 10 → 11                          |
| `ring`   | Jari manis, ruas tengah      | 14 → 15                          |
| `pinky`  | Kelingking, ruas tengah      | 18 → 19                          |

### Konvensi sumbu sensor — TODO(user): verifikasi dengan pemasangan asli
Saat tangan kanan **datar, telapak menghadap ke bawah, jari lurus ke depan**:
- **X** = searah tulang / ke arah ujung jari
- **Y** = ke arah sisi jempol
- **Z** = ke atas (keluar dari punggung tangan / punggung jari)

Frame `palm`: X = pergelangan(0) → tengah antara MCP telunjuk(5) & MCP kelingking(17);
Z = normal punggung tangan; Y = Z × X.
Frame jari: X = arah tulang segmen; Z = komponen normal `palm` yang tegak lurus X; Y = Z × X.
> **Hybrid robust (disetujui user, 2026-11-30).** Rumus di atas singular saat ruas sejajar
> normal palm (tekuk total ≈ 90°) dan membalik 180° setelah melewatinya. Implementasi
> (`rotations._finger_frame`): sumbu engsel Y = Z_palm × X diarahkan ke engsel referensi
> jari (dari template); bila |Z_palm × X| < 0,5 di-blend halus ke engsel dari bidang ruas
> proksimal–tengah (+ sedikit engsel referensi sebagai pengaman). Di luar zona itu hasilnya
> identik dengan rumus kontrak (diuji di `tests/test_rotations.py`).

Frame dunia W untuk `q_palm`: X = maju (arah pandang signer), Y = kiri signer, Z = atas.
Dari kamera MediaPipe (video tidak di-mirror): maju = −z_cam, kiri = +x_cam, atas = −y_cam.

### Kalibrasi
Pose kalibrasi = tangan datar seperti di atas → **semua quaternion relatif = identitas**.
Di glove asli: rekam ±2 detik pose kalibrasi di awal sesi, simpan sebagai offset.
Data virtual (opsi (a), disetujui user 2026-11-30): **satu template tangan datar sintetis**
(`rotations.synthetic_flat_hand`) untuk semua signer; `q_rel_cal = q_ref⁻¹ ⊗ q_rel`.
Template dari rekaman tangan user bisa menggantikannya nanti.

### Sinyal & format data
- Sampling **50 Hz**.
- Quaternion urutan **(w, x, y, z)** di semua file CSV.
  ⚠️ `scipy.spatial.transform.Rotation.as_quat()` memakai urutan **(x, y, z, w)** —
  selalu konversi eksplisit lewat helper di `signova/rotations.py`.
- Konsistensi tanda: paksa kontinuitas antar frame (jika dot(q_t, q_{t-1}) < 0, balik q_t),
  lalu untuk fitur model paksa `w ≥ 0`.
- Fitur model per frame (27 dimensi):
  `q_palm(4) + q_rel[thumb,index,middle,ring,pinky](5×4=20) + gyro_palm(3, rad/s)`
  dengan `q_rel = q_palm⁻¹ ⊗ q_finger`.
  Opsional **+ acc_palm(3, m/s²) = 30 dimensi** (disetujui user 2026-12-01): percepatan linear
  (tanpa gravitasi) dalam frame sensor palm. Fase 3 membandingkan 27 vs 30 fitur.
- `gyro_palm` = kecepatan sudut dalam frame sensor palm, ω = 2·vec(q⁻¹ ⊗ dq/dt).
  `acc_palm`: glove = akselerometer palm − gravitasi (dari quaternion DMP), frame sensor;
  virtual = turunan kedua `wrist_cam` WiLoR (lihat catatan dataset).

### Skema CSV per klip (virtual & asli identik)
```
t, label, signer, source,
palm_w,palm_x,palm_y,palm_z,
thumb_w,...,thumb_z, index_w,...,index_z, middle_w,...,middle_z,
ring_w,...,ring_z, pinky_w,...,pinky_z,
gyro_x,gyro_y,gyro_z, acc_x,acc_y,acc_z
```
- `t` dalam detik, `source` ∈ {`virtual`, `glove`}.
- Kolom jari berisi **quaternion relatif** (sudah dikalibrasi).

---

## Struktur repo
```
signova-slr/
├── CLAUDE.md
├── pyproject.toml / requirements.txt
├── data/                 # di .gitignore
│   ├── raw/wl_bisindo/   # diisi user (download manual dari Kaggle)
│   ├── virtual/          # hasil Fase 1–2 (CSV per klip)
│   └── glove/            # rekaman glove asli (Fase 4)
├── signova/
│   ├── rotations.py      # helper quaternion, frame builder, konversi urutan
│   ├── landmarks.py      # ekstraksi MediaPipe dari video
│   ├── virtual_imu.py    # landmark → quaternion relatif → gyro virtual
│   ├── augment.py        # domain randomization
│   ├── dataset.py        # loader + resample panjang tetap + augmentasi
│   ├── model.py          # GRU & 1D-CNN
│   ├── train.py          # pretrain / finetune
│   ├── evaluate.py       # leave-one-signer-out, confusion matrix
│   └── realtime.py       # sliding window + smoothing + threshold
├── tools/
│   ├── visualize_clip.py # plot sudut tekuk per jari vs waktu (+ frame video)
│   └── recorder.py       # perekam data glove via serial (+ video opsional)
├── firmware/             # signova_watch/ = firmware jam kanan (ESP32-S3 + 6×MPU6050 + TCA9548A) & kiri (3 × ESP32-C3)
├── app/                  # app Android Flutter (spesifikasi: docs/spesifikasi_app.md)
└── tests/
```

## Lingkungan
- Python 3.11, virtualenv di `.venv`.
- Paket: `mediapipe` (pakai **Tasks API `HandLandmarker`**, bukan `mp.solutions` lama; kini hanya
  pembanding — sumber utama WiLoR, lihat catatan dataset), `opencv-python`, `numpy`, `scipy`, `pandas`,
  `matplotlib`, `torch`, `scikit-learn`, `pyserial`, `pytest`.
- Ekstraksi WiLoR memakai env terpisah **`.venv-wilor`** (`wilor-mini`, torch 2.5 CUDA, numpy<2,
  ultralytics 8.1, chumpy): `.venv-wilor/bin/python -m signova.wilor_landmarks`. Bobot di
  `models/wilor/pretrained_models/` (MANO_RIGHT.pkl: lisensi MANO non-komersial, user sudah registrasi).
- Jangan mendownload dataset sendiri; user meletakkannya di `data/raw/wl_bisindo/`.
- Data dan video tidak di-commit. Model: hanya yang final (disetujui user 2026-12-18) — `models/letters/`, `models/phase3_combined/` (cnn27, cnn30), fine-tune glove `models/letters_glove_hinge/mlp_{one10,two26}_ft.pt`, dan ONNX app `app/assets/models/`; versi lama, salinan bertanggal, WiLoR/MediaPipe tidak.

---

## FASE KERJA
**Aturan: kerjakan satu fase per sesi. Jangan lanjut ke fase berikutnya sebelum
kriteria selesai terpenuhi dan user menyetujui.**

### Catatan dataset WL-BISINDO (hasil pemeriksaan 2026-11-30)
- 1600 `.mp4` datar, nama `signer{S}_label{L}_sample{N}.mp4`, label 0–31 (`signova/wl_bisindo.py`).
- Tidak seimbang: signer0 hanya label 0–11; signer1 & 2 punya 15 sampel untuk label 12–31.
- Video tidak di-mirror; label handedness MediaPipe Tasks = tangan asli signer (tetapi MediaPipe
  kadang menukar label kanan/kiri, terutama signer3 — WiLoR tidak).
- FPS bervariasi (≈27,7–30): selalu pakai timestamp per frame.
- Smoothing One-Euro dilakukan pada landmark (zero-phase, maju-mundur) sebelum membangun frame.
- **Sumber 3D = joint MANO dari WiLoR** (`signova/wilor_landmarks.py`, `virtual_imu --source world`;
  disetujui user 2026-11-30, menggantikan image landmarks MediaPipe). Pilot 12 klip: deteksi
  klip sulit signer4 13–25% → 55–59%, semua klip "ok", jari lurus terbaca 0–5°.
  Alur: `data/cache/landmarks_wilor` → `data/virtual`. Format cache sama dengan MediaPipe
  (slot 0 = tangan kanan signer; `world` = joint metrik wrist-centred, sumbu kamera).
- (Riwayat MediaPipe) world landmarks MediaPipe membengkokkan jari lurus ±40–80°; image landmarks
  ±0–15° → sempat dipakai (`--source image`). Cache lama di `data/cache/landmarks*`,
  CSV lama di `data/virtual_mediapipe`.
- Deteksi hilang terutama saat **telapak membalik** (miring/buram) dan di awal/akhir klip.
  Kebijakan (opsi A + C, disetujui user 2026-11-30; A hanya untuk jalur MediaPipe, tidak
  dipakai dengan WiLoR):
  - `signova/redetect.py`: deteksi ulang hanya celah interior ≤ 3 frame (crop ROI dari
    frame tetangga, confidence 0,3); diterima hanya jika konsisten dengan tetangga
    (palm di jalur rotasi ±30°, tiap jari ≤ 45° dari salah satu tetangga).
    Alur cache: `data/cache/landmarks` → `data/cache/landmarks_redetect` → `data/virtual`.
  - `virtual_imu`: buang spike 1 frame (> 45°), buang potongan deteksi < 4 frame yang
    terisolasi celah > 0,15 s; celah tetap di-slerp tetapi dicatat.
  - `_manifest.csv` per klip: `coverage`, `max_gap_s`, `n_long_gaps`, `n_ambiguous_flips`
    (palm berputar ≥ 150° melintasi celah → arah slerp ambigu), `quality` ∈ ok/warn/bad
    (bad: coverage < 0,5 atau celah > 0,3 s). Fase 3 memfilter berdasarkan kolom ini.
  - Opsi B (WiLoR) kini dipakai, lihat di atas. Cadangan berikutnya: metode temporal (HaWoR/Dyn-HaMR).
- **Frame buram (motion blur)** (disetujui user 2026-11-30): pada tangan buram WiLoR menebak
  bentuk jari (sering kepalan padahal terbuka), orientasi telapak tetap wajar.
  `signova/sharpness.py` menyimpan `sharpness` (2,N) di cache = variansi Laplacian crop tangan
  (128×128). Buram jika < 0,25 × persentil-75 ketajaman klip, diperlebar 1 frame ke kiri/kanan
  (onset/offset setengah buram). Di frame buram **rotasi jari di-slerp dari frame tajam**,
  **palm tetap dipakai** (`clip_to_frame(finger_ok=...)`); manifest mencatat `n_blurry`
  (umumnya 20–45% frame). Batasan: perubahan bentuk jari tepat saat buram hanya terbaca sebagai
  transisi halus. Alur: `wilor_landmarks` → `sharpness` → `virtual_imu`.
- **Posisi pergelangan** (`wrist_cam`, (2,N,3) m, sumbu kamera) disimpan di cache WiLoR (disetujui
  user 2026-11-30) dan sejak Fase 2 mengisi `acc_x/y/z` (disetujui 2026-12-01).
  Kedalaman z bergantung asumsi fokus WiLoR (`focal_px` ≈ 37 500 px → z ≈ 34 m); diskala ulang
  `z' = z · 1500 / focal_px` (`ACC_FOCAL_PX`, kamera ponsel ±65° HFOV), x/y tidak terpengaruh.
  Kedalaman berderau (≈7× sumbu bidang gambar), maka low-pass zero-phase per sumbu dunia:
  maju 1,5 Hz, kiri & atas 5 Hz (`ACC_CUTOFF_HZ`), lalu turunan kedua → frame sensor palm.
  Dalam isyarat |acc| median 2,9 m/s², p90 8 m/s² (firmware: pakai rentang akselerometer ±8 g).
- **Glitch palm** (disetujui user 2026-12-01): WiLoR kadang membalik palm 90–180° selama 2–4 frame
  (81% di frame buram). Langkah palm > 1500°/s dianggap tidak fisik; potongan ≤ 4 frame di antara
  langkah seperti itu (atau langkah dan tepi klip) dibuang dan di-slerp (`find_palm_glitches`,
  manifest `n_palm_glitches`). Hasil: 1716 frame/681 klip; kualitas ok 1563, warn 35, bad 2.
- **Rentang isyarat aktif** (disetujui user 2026-11-30): CSV tetap utuh; `_manifest.csv` mencatat
  `t_sign_start`/`t_sign_end` (waktu CSV) = rentang tanpa fase tangan naik dari bawah / turun di akhir.
  Deteksi (`virtual_imu.active_span`): kecepatan vertikal pergelangan di gambar > 0,4 tinggi-frame/s
  yang menyentuh tepi klip (mulai ≤ 3 frame dari tepi); maks. 35% durasi per sisi; gerakan turun
  di tengah isyarat tetap masuk. Gerakan naik di awal dipotong seluruhnya; gerakan turun di akhir baru
  dihitung transisi mulai frame pertama yang turun > 0,7 tinggi-frame/s (`SIGN_V_FAST`), karena isyarat
  sendiri bisa turun pelan (mis. Berangkat melambai ke depan). Dicek per frame: Tuli/Berangkat (signer3),
  Saya (signer1) meleset ±1–2 frame (disetujui user 2026-12-01). Rentang aktif rata-rata 60–75% klip.
  Batasan (diterima user): isyarat yang diawali bagian bawah lalu naik tanpa jeda (mis. Berangkat
  signer3 sample2: telapak datar di depan perut → naik ke wajah) ikut terpotong sebagai "tangan naik". Fase 3: rentang aktif → label kata, sisanya → contoh kelas `idle`.

### Catatan dataset CAPSI (capsi.uns.ac.id, 2026-12-06)
- Izin pemakaian dari pemilik situs didapat user. Dikumpulkan dengan `tools/scrape_capsi.py` →
  `data/raw/capsi/` (`videos/*.mp4`, `index.csv`, `categories.json`, `catalogue.json`): 804 kata, 34 kategori.
- **Satu peraga, satu sampel per kata**, latar biru, frontal, tidak di-mirror, tangan dominan kanan,
  720p/25 fps umumnya. Tidak cukup untuk melatih sendiri; dipakai sebagai acuan bentuk baku / peraga uji.
- 16 dari 32 kata WL-BISINDO ada di CAPSI (Cari, Hari, Lagi, Maaf, Makan, Saya, Terima kasih, Tuli,
  Siapa, Merah, Kuning, Hijau, Hitam, Dengar, Teman, Keluarga); Terima kasih & Teman dicek sama gerakannya.

### Catatan dataset "BISINDO 40 Kata" (Kaggle anggiyohanespardede, MIT; pilot 2026-12-07)
- `data/raw/40_kata/<Kata>/BISINDO_<Kata>_NNN.mp4`: 40 kata × 50 klip, 400×300 @ 30 fps, 1,6–3,4 s. Hampir semua
  **satu peraga** (dua latar: hijau / dinding, 25 klip masing-masing); Kapan (perempuan) & Terima Kasih (laki-laki lain,
  jauh dari kamera) peraga lain. 9 kata sama dengan WL: Apa, Bagaimana, Belajar, Dimana, Kapan, Makan, Saya, Siapa,
  Terima Kasih. Alur: `tools/kata40.py` (extract → `data/cache/landmarks_40kata`, convert → `data/virtual_40kata`,
  evaluate/sheet → `reports/kata40/`), stem klip `<Kata>__NNN`, signer `kata40`.
- Pilot 52 klip (13 kata × 4): WiLoR tetap bagus walau tangan hanya 30–55 px (overlay pas), deteksi kanan 60–100%,
  kualitas ok 48 / bad 4 (semua Terima Kasih: tangan ±15 px). Model kata (ensemble 5 LOSO): cnn27 18/36, tetapi
  kata dengan **bentuk sama** dengan WL (Belajar, Kapan, Makan 4/4, Siapa 3/4, Saya 2/4) = 17/20; yang gagal
  bentuknya beda (varian): Apa (WL satu tangan telapak atas, 40K dua tangan terbuka digoyang), Di mana (WL telapak
  atas, 40K telunjuk ke atas → selalu "Dengar"), Terima kasih (WL dari dagu ke telapak, 40K dua lengan ditumpuk),
  Bagaimana. → model kata cukup general untuk orang baru bila bentuk isyarat sama; varian harus diputuskan user.
- **Semua 2000 klip diproses** (2026-12-07): kualitas ok 1919, warn 32, bad 49 (48 di antaranya Terima Kasih, tangan ±15 px).
  Deteksi kanan rata-rata 64–98% per kata. Evaluasi 50 klip/kata (cnn27 ensemble): bentuk sama 92% (Kapan 100, Makan 100,
  Siapa 90, Belajar 88, Saya 84 — Saya→Kuning), semua 9 kata 53%; Apa 0 (→Bagaimana), Bagaimana 12 (→Di mana), Di mana 0
  (→Dengar), Terima kasih 0 (→Air/Malam). Laporan `reports/kata40/evaluate_shared.csv`.
- **Model kata gabungan** (disetujui user 2026-12-07: "gabung yang bagus saja"): 40 Kata tanpa varian (Apa, Bagaimana,
  Dimana, Terima Kasih; `dataset.KATA40_EXCLUDE`) dan tanpa klip bad; 5 kata bentuk sama → kelas WL, 31 kata baru → kelas baru
  (64 kelas, indeks WL tetap). Klip `NNN % 5 == 0` = hold-out tetap (360 klip). `train.py --extra-data data/virtual_40kata`
  → `models/phase3_combined/<arch><F>/` (model lama `models/phase3` tetap); LOSO hanya signer WL, kata40 selalu di latih.
  Hasil: LOSO kata WL cnn27 0,917 (lama 0,919), cnn30 0,921 (lama 0,936) — ±30% salah WL kini ke kelas baru;
  hold-out 40 Kata 0,997 (peraga sama → optimistis, belum teruji orang lain). Laporan `reports/phase3_combined/`.
  Realtime: `--word-dir models/phase3_combined`. Acuan: `tools/word_reference_sheet.py` → `reports/kata40/acuan_kata_baru.jpg`
  (31 kata baru) / `acuan_kata_shared.jpg`. Dua tangan (kiri terangkat ≥ 50% rentang): Baik, Berdiri, Bingung, Duduk, Membaca,
  Menulis, Mereka, Ramah, Senang, Tidur; Apa Kabar kadang. **Catatan**: 8 kata (Duduk, Tidur, Menulis, Ramah, Berdiri, Pendek,
  Tinggi, Membaca) video mulai dari tangan di bawah → rentang aktif masih memuat 20–32% frame tangan naik (keseluruhan 5%).

### Jalur tambahan: huruf (alfabet BISINDO) — disetujui user 2026-12-07
- **Tambahan, bukan pengganti**: jalur kata (Fase 1–5 di bawah) tetap berjalan seperti semula.
- Huruf hampir semuanya pose diam (gerak: J, Z) → klasifikasi bentuk jari, gyro/acc kurang penting.
- Dari video CAPSI: satu tangan = C, E, I, J, L, O, R, U, V, Z; dua tangan = A, B, D, F, G, H, K, M, N,
  P, Q, S, T, W, X, Y. Glove kanan saja → mulai dari 10 huruf satu tangan; huruf dua tangan setelah glove kiri.
- Data: CAPSI (1 sampel/huruf) hanya acuan; data latih dari rekaman glove (atau video/gambar yang
  diproses WiLoR). Rincian langkah belum ditetapkan — tanyakan user sebelum mulai.
- Analisis awal (2026-12-07, `tools/capsi_letters.py`): WiLoR → `data/cache/landmarks_capsi` →
  `data/virtual_capsi/letters/<L>_<hand>.csv`; laporan `reports/capsi_letters/`. Deteksi tangan kiri saat
  hold cocok 26/26 dengan daftar satu/dua tangan. Pasangan rawan (tangan kanan, jari + palm, RMS < 20°):
  R–U, B–E, Q–Y, A–D, D–Q. Satu tangan: R–U 14°, C–U 25°, sisanya ≥ 50°. WiLoR meremehkan tekuk
  kelingking pada L (43° padahal terlipat). Satu peraga & satu sampel → hanya indikatif.
- Data latih huruf (opsi a, disetujui user 2026-12-07; glove belum dirakit): video HP beberapa orang,
  protokol `docs/protokol_rekam_huruf.md` → `data/raw/letters_video/pNN_<L>.mp4` (10 ulangan per video,
  tangan turun di antara ulangan) + `pNN_idle.mp4`, `pNN_kalibrasi.mp4`, `peserta.csv`.
  Skrip pemrosesan (potong ulangan otomatis) dibuat setelah video uji pertama (p01_V, p01_J) masuk.
  → **Ditunda**: user memilih dataset publik dulu (perekaman tetap cadangan).
- **Dataset gambar `data/raw/bisindo_alphabet_agungmrf`** (Kaggle agungmrf, diunduh user 2026-12-07):
  format YOLO, 11 470 gambar, tetapi `flip*`/`rotate*`/`augmented_image*` = salinan augmentasi → dibuang.
  Foto asli 1 376: `image_N` = ±807 foto dari ±36 orang (satu foto per huruf per orang, tanpa ID orang;
  nomor N TIDAK konsisten antar huruf), O pakai `IMG*` (beberapa orang), sisanya close-up satu orang.
  Alur: `signova.wilor_images` (env `.venv-wilor`) → `data/cache/alphabet_agungmrf_wilor.npz` →
  `tools/alphabet_agung.py` → `data/virtual_letters/agungmrf_poses.csv` (q_palm + q_rel terkalibrasi per foto,
  kolom `person` = p01–p36 hasil k-means berkendala satu-foto-per-huruf; kelompok besar bersih, kelompok kecil
  bercampur) + `reports/alphabet_agungmrf/`. Uji kasar leave-one-person-out nearest-centroid: 26 huruf 65%
  (jari) / 78% (jari + palm); 9 huruf satu tangan (tanpa O) 92% / 97%. Acuan CAPSI kurang andal sebagai
  template (1 sampel) → pakai data multi-orang sebagai acuan.
- **Uji coba nanti: mode manual** (disetujui user 2026-12-07): pengguna memilih mode huruf / mode kata di
  aplikasi, hanya satu model aktif. Mode otomatis (kedua model bersamaan) baru setelah mode manual terbukti.
- **Model huruf** (`signova/letters.py`, test `tests/test_letters.py`): pose statis → fitur 23 =
  q_rel 5 jari (w ≥ 0) + arah gravitasi di frame sensor palm (yaw palm sengaja dibuang: MPU6050 tanpa
  magnetometer drift yaw). MLP 2×128, augmentasi pose ala glove (`augment_poses`: mounting, kalibrasi, drift
  yaw jari, derau, + galat WiLoR 6°). Kelas `idle` = frame WL-BISINDO virtual yang hampir diam
  (|gyro| < 1,5 rad/s). CV 5 lipatan per orang (idle per signer WL). Hasil (2026-12-07):
  `one10` (10 huruf satu tangan + idle): huruf 0,96 bersih / 0,94 derau glove, idle recall 0,88;
  `all26`: huruf 0,84 / 0,77, idle 0,75 (D, C, Q, X, A rendah — perlu tangan kiri).
  Model: `models/letters/mlp_<set>.pt`; laporan `reports/letters/<set>/`.
  **Model dua tangan `two26`** (disetujui user 2026-12-07; `one10` & `all26` tetap dipakai/disimpan): sampel = pose kanan +
  pose kiri **dicermin jadi tangan kanan** (seperti glove kiri yang dirakit cermin), q (12,4), kiri absen = nol. Fitur 47 =
  kanan 23 + kiri 23 + flag kiri-aktif; kiri aktif = terdeteksi dan tidak menggantung (sumbu x palm kiri tidak ≤ 45° dari
  bawah; aturan yang sama dipakai glove kiri nanti untuk membedakan tangan istirahat). Data: kolom `left_*` di
  `agungmrf_poses.csv` (98% foto huruf dua tangan punya kiri; foto huruf dua tangan tanpa kiri dibuang); idle: separuh frame
  diberi tangan kiri aktif dari foto lipatan yang sama. Batasan: posisi sentuh antar tangan tidak terukur IMU → tidak dipakai.
  Realtime: `Frame.q_left`, `WebcamSource` membaca kedua tangan; `two26` = bawaan `webcam` & `test` (disetujui user 2026-12-08; `replay` tetap `one10`, CSV CAPSI hanya kanan). Webcam (2026-12-08, disetujui user): bawaan = pemrosesan awal (resolusi penuh, tangan kiri tiap frame, gyro/acc dari sampel berurutan) karena versi cepat terasa kacau (penyebab belum dipastikan); opsi cepat: `--max-width 1280 --left-every 1` (kiri hanya bila model memakainya → kata ±19 fps), `--diff-base 0.07` (gyro/acc dari sampel berjarak tetap). Model kata bawaan webcam = `models/phase3_combined` (replay tetap `models/phase3`); `--record FILE.mp4` (+ `_t.npy`) untuk memutar ulang sesi persis; `--cam /dev/videoN`, `--flip-input`, `--display-width`. Batasan: O tanpa ID orang
  (lipatan acak, bisa bocor); J & Z bergerak tetapi dilatih dari foto diam; idle (video) vs huruf (foto)
  beda domain → model bisa sebagian belajar domain; semua belum diuji dengan glove asli.
- **`signova/realtime.py`** (prototipe, 2026-12-07; test `tests/test_realtime.py`): inti terpisah dari sumber data.
  Mode huruf: tunggu tangan diam 0,3 s (gyro palm < 1 rad/s, jari < 90°/s diukur dalam 0,1 s) → pose rata-rata →
  MLP, ambang 0,5, sekali per tahan (huruf sama lagi hanya setelah gerak ≥ 0,5 s). Mode kata (**sementara**, menjawab
  pertanyaan terbuka Fase 3 dengan segmentasi gerak, belum disetujui sebagai keputusan final): histeresis gerak →
  segmen → 16 sub-jendela terpangkas (0–30% tiap ujung) → model Fase 3, kata non-idle paling yakin, ambang 0,5.
  **Uji terpandu huruf** (`realtime test --person NAMA [--reps 5 --letters CILV --timeout 8]`, env `.venv-wilor`):
  program menampilkan huruf acak (blok seimbang, tanpa huruf sama berturut-turut), keluaran pertama menentukan
  percobaan; tombol spasi mulai/jeda, n lewati, u ulangi, q simpan → `reports/realtime/sessions/huruf_<nama>_<waktu>`
  (`.csv`, `_ringkasan.txt`, `_confusion.png`).
  Sumber: `replay` (CSV virtual + augmentasi glove, diskor otomatis), `webcam` (WiLoR langsung, jalankan dengan
  `.venv-wilor`; `--cam video.mp4 --headless` untuk uji tanpa kamera), glove menyusul Fase 4.
  Replay: huruf (CAPSI, orang baru, derau glove) 83–90% benar tanpa keluaran berlebih; kata (LOSO) signer3 72%,
  signer1 90%. **Temuan**: kata CAPSI (16 kata sama) hanya 6/15 benar, juga lewat pipeline offline → model kata
  kurang general ke peraga/gaya lain (Makan, Saya, Merah → "Belajar"); fine-tune dengan data pengguna (Fase 5) penting.
  Perbandingan frame (`reports/realtime/compare_*.jpg`): **Saya** beda bentuk (CAPSI telunjuk menunjuk dada, WL
  telapak terbuka di dada); **Makan** CAPSI dua tangan (kiri = "piring", kanan ke mulut), WL satu tangan di mulut;
  **Merah** sama konsep (telunjuk di bibir/dagu), orientasi tangan beda. → sebagian variasi daerah (UNS/Solo vs
  WL Banten), jangan campur CAPSI ke training tanpa cek per kata; kosakata uji coba harus mengikuti varian pengguna.

- **Mode otomatis (huruf + kata bersamaan)** (disetujui user 2026-12-08; backup kode sebelumnya di
  `backups/2026-12-08_sebelum_mode_otomatis/`): `realtime.AutoRecognizer` = wasit di atas `LetterRecognizer` + `WordRecognizer`
  (keduanya membaca tiap frame). Keluaran ditahan 0,7 s; mode eja setelah 2 huruf (jeda < 2 s) → kata hanya diterima jika kuat
  (conf ≥ 0,85, ≥ 0,6 s); huruf tepat sebelum/sesudah kata: kata menang jika conf ≥ huruf + 0,1; huruf di dalam gerakan kata yang
  yakin (≥ 0,85) dibuang; huruf menunggu selama segmen kata masih terbuka. **Huruf dua tangan** (`Event.hands = 2`, kiri aktif saat tahan): kata harus ≥ huruf + 0,3, juga di dalam gerakan kata — model kata hanya melihat tangan kanan, sehingga gerak menuju A/T (telunjuk bertemu) terbaca Teman (WL label 25, telunjuk dikaitkan); laporan user 2026-12-08. Cek video: Teman WL 6/6 tetap Teman, A/T CAPSI tetap huruf. Webcam `--mode auto`, tombol `m` huruf → kata → otomatis.
  Evaluasi offline `tools/eval_auto.py` (replay CSV + derau glove; grid `reports/realtime/auto/grid.csv`, laporan `report.md`):
  kata saja 0,77 (manual 0,80), campuran kata + ejaan **0,81** (manual huruf 0,55 / kata 0,31), huruf terpisah 0,90 (= manual),
  mengeja cepat 0,84 (manual 0,86). Glove nanti: struktur wasit tetap, angka ambang disetel ulang dari rekaman glove (Fase 5).

### Fase 1 — Video → landmark → quaternion relatif
1. Periksa struktur `data/raw/wl_bisindo/` (format video/label/signer) dan laporkan
   ke user sebelum menulis loader. Jika dataset sudah menyediakan keypoint, laporkan juga.
2. Ekstrak world landmarks tangan dominan per frame (simpan cache `.npz`).
   Jika signer kidal / tangan dominan kiri → mirror ke kanan.
3. Bangun frame `palm` & frame tiap segmen sesuai kontrak, hitung `q_rel`.
4. Haluskan (One-Euro filter), resample ke 50 Hz dengan **slerp**.
5. Tulis CSV per klip sesuai skema (kolom gyro boleh diisi di Fase 2).
6. **Test** (`tests/test_rotations.py`): tangan sintetis datar → identitas;
   jari ditekuk 90° sintetis → rotasi 90° pada sumbu yang benar; konversi urutan
   quaternion bolak-balik konsisten.
7. `tools/visualize_clip.py`: plot sudut tekuk tiap jari untuk 3 klip contoh.

**Selesai jika:** semua test lulus, dan plot 3 klip terlihat masuk akal menurut user.
> **Status: SELESAI (disetujui user 2026-12-01).** 62 test lulus; 1600 CSV di `data/virtual`
> (WiLoR, 95% klip `ok`); plot & overlay contoh di `reports/phase1_wilor/`.

### Fase 2 — Gyro virtual & augmentasi
1. Gyro palm dari turunan orientasi: `ω = 2·(q⁻¹ ⊗ dq/dt)` (bagian vektor), dalam frame sensor.
2. `augment.py`: offset rotasi acak per sensor (±10–15°), noise Gaussian, bias & drift
   gyro, drift yaw lambat per sensor (MPU6050 tanpa magnetometer), time-warp, frame drop.
3. Test: rotasi konstan diketahui → gyro yang dihitung sesuai.

> **Implementasi:** `rotations.body_angular_velocity` (selisih pusat pada grup rotasi, dihitung di
> timestamp video lalu interpolasi linear ke 50 Hz); `signova/augment.py` (`AugmentConfig`, efek
> diturunkan dari rantai kalibrasi glove: offset pemasangan jari hilang di pose datar tetapi tampak
> saat ditekuk; drift yaw relatif jari–palm; acc ikut offset pemasangan palm, skala ±20%, bias, noise;
> time-warp menskala gyro × kecepatan, acc × kecepatan²). Plot: `tools/visualize_augment.py` →
> `reports/phase2/`. Test: `tests/test_gyro.py`, `tests/test_acc.py`, `tests/test_augment.py`.

**Selesai jika:** test lulus, contoh hasil augmentasi divisualisasikan.
> **Status: SELESAI (disetujui user 2026-12-01).** 98 test lulus; 1600 CSV `data/virtual` berisi
> gyro + acc; plot augmentasi di `reports/phase2/`.

### Fase 3 — Model & pretrain (data virtual)
1. `dataset.py`: resample tiap klip ke 64 frame, split **per signer**, kelas `idle`.
2. `model.py`: GRU 2 lapis (hidden 128) → pooling → linear; alternatif 1D-CNN.
3. `train.py --mode pretrain`: AdamW lr 1e-3, augmentasi on-the-fly, early stopping.
4. `evaluate.py`: akurasi per signer yang di-hold-out, confusion matrix (PNG).

> **Implementasi:** `dataset.py` (rentang aktif → kata, sisa klip ≥ 0,2 s → `idle`; klip `bad` dibuang;
> crop 50 Hz + jitter ujung ±0,1 s → `augment.augment` → slerp ke 64 frame; normalisasi per kanal dari
> data latih; validasi = 15% klip signer latih, stratifikasi; sampler seimbang per kelas, idle ×3).
> **Bank augmentasi** (`augment_bank`, 32 versi/contoh, `data/cache/phase3_augbank_*.npy`, 387 MB) dibuat
> sekali (±5 menit, 2 proses) agar CPU tidak panas; `--live-augment` = on-the-fly lama.
> `model.py`: Bi-GRU 2×128 / 1D-CNN, pooling mean+max. `train.py --loso`, AdamW lr 1e-3, early stopping
> (patience 30 pada akurasi validasi). Checkpoint `models/phase3/<arch><F>/test_<signer>.pt`;
> `evaluate.py` → `reports/phase3/`. Test: `tests/test_dataset.py`, `tests/test_model.py`.

**Selesai jika:** pipeline training jalan end-to-end dan laporan evaluasi tersimpan.
> **Status: SELESAI (disetujui user 2026-12-01).** 113 test lulus. LOSO akurasi kata (32 kata, signer
> baru): gru27 0,921, gru30 0,906, cnn27 0,919, **cnn30 0,936** (top-5 0,99, recall idle 0,95–0,98);
> signer3 tersulit (0,82–0,90). Kandidat pretrain Fase 5: **cnn27 & cnn30** (keputusan 27 vs 30 di data
> glove). Satu seed saja (uji multi-seed dilewati, disetujui user) → selisih 1–2 poin belum pasti.
> Terbuka untuk Fase 5: training meregangkan rentang 0,3–2 s ke 64 frame, sedangkan real-time memakai
> jendela tetap 2 s — putuskan dulu (latih ulang jendela waktu tetap atau potong rentang dulu).

### Fase 4 — Firmware & perekam (setelah glove dirakit)
1. `firmware/`: ESP32 + 6×MPU6050 via TCA9548A (I2C 400 kHz), kalibrasi offset gyro saat start,
   output serial 50 Hz:
   `seq,palm_w,palm_x,...,pinky_z,gyro_x,gyro_y,gyro_z,acc_x,acc_y,acc_z` (quaternion absolut,
   belum relatif; acc palm mentah, gravitasi dikurangi di recorder).
   Mulai dengan 2 sensor (palm + index) sebelum 6 sensor.
   > **Firmware jam (disetujui user 2026-12-14)**: `firmware/signova_watch/` (README di sana), satu sketch untuk
   > **jam kanan** (6 IMU + 2 tombol + OLED + DFPlayer) dan **jam kiri** (6 IMU), XIAO ESP32-S3. Keduanya **BLE langsung
   > ke HP** (tanpa ESP-NOW; firmware lama `firmware/Signova_firmware/` ditinggalkan: tanpa palm, data mentah 100 Hz,
   > ESP-NOW+BLE kehilangan ≥ 99% paket). **Fusi**: bawaan **Mahony di ESP32** (accel ±8 g, gyro ±2000°/s, 100 Hz →
   > 50 Hz, Kp 0,3; Kp 5 selama 2 s pertama) menggantikan DMP; **DMP tetap tersedia** lewat `FUSION_MODE` (accel ±2 g) untuk
   > dibandingkan di hardware. Bias gyro: kalibrasi saat boot + perintah, diperhalus otomatis saat sensor diam 1 s.
   > Tombol: firmware hanya kirim tekan/tahan; app: B1 = YA, B2 = BUKAN, tahan B1 = kalibrasi pose, tahan B2 = jeda.
   > Sumbu tangan kiri: Y = Z × X (ke kelingking); pencerminan di app. Protokol BLE v1 (`protocol.h`): FramePkt 70 B
   > 50 Hz (6 quaternion /16384, gyro palm /500 rad/s, acc palm /100 m/s² termasuk gravitasi, seq, t_us, ok_mask), MTU ≥ 73.
   > Simulasi seluruh firmware di PC (`tests/sim/run_sim.sh`, HW tiruan: TCA + 6 MPU6050, tombol, DFPlayer, OLED, "HP") lulus
> kanan 28 / kiri 18 pemeriksaan; sensor tersambung ulang melanjutkan heading (`seedHinge`). Test PC `tests/run_host_tests.sh` 63 lulus (simulasi: kemiringan ≤ 4° pada gerak 3 m/s², q_rel terkalibrasi < 0,5°;
   > bias 0,6°/s tak dikoreksi → yaw palm drift 12°/25 s). Kompilasi 4 varian lulus (±0,58 MB). **Belum diuji di hardware.**
   > **Alat cek di laptop** (2026-12-14): `signova/watch.py` (decoder protokol v1, `PoseCalibration`: yaw palm dibuang,
   > q_rel_cal, acc_lin; `GloveMonitor`), `tools/watch_serial.py` (USB: plot tekuk langsung, rekam CSV, `--replay`),
   > `tools/watch_ble.py` (bleak, kedua jam sekaligus, waktu jam → laptop lewat PING, perintah OLED/audio/kalibrasi).
   > `tests/test_watch_tools.py` 13 lulus (decoder vs struct C++ firmware; watch_serial vs firmware simulasi lewat pty:
   > rentang tekuk = kebenaran 40/90/70/60/50°). `pyserial`, `bleak` masuk requirements. BLE belum dicoba dengan radio asli.
   > **Flash pertama jam kanan** (2026-12-14, XIAO ESP32-S3, MAC 44:BD:8D:71:37:C0): boot OK, OLED terdeteksi, 6 MPU6050 di
   > TCA ch2–7 → `SENSOR_TCA_CH = {7,2,3,4,5,6}` (palm = 7 **tebakan**, cek urutan dengan perintah `w`), 50 Hz tanpa celah.
   > Temuan: `CDCOnBoot=cdc` = USB CDC MATI di core 3.3 (diperbaiki di build.sh); accelerometer beberapa sensor salah skala
   > ±5–9 % (deteksi diam kini memakai variasi |a|; kalibrasi accel 6 posisi = pekerjaan lanjutan); kalibrasi gyro boot
   > gagal karena kriteria "rentang < 3,4°/s" terlalu ketat untuk tangan (getaran mikro std 0,3–1,3°/s) → kini jendela 2 s:
   > std gyro < 2°/s, beda rata-rata paruh < 0,6°/s, arah gravitasi < 1° (diuji di glove: 4/4 OK dipakai di tangan).
   > **Cek terpandu GUI** (`tools/watch_check_gui.py`, logika `signova/watch_check.py`, diminta user 2026-12-14): goyang tiap jari →
   > channel per jari (palm = sisa), pose datar / jari ke lantai / miring → `AXIS_MAP` (24 pemasangan teruji), tombol/OLED/suara;
   > hasil `reports/watch_check/*.json` (Claude membaca lalu memperbarui config.h). Firmware mencetak `map ±X±Y±Z` per sensor saat boot.
   > `tests/test_watch_check.py` (wizard ujung-ke-ujung dengan jam demo berkanal & pemasangan acak).
   > **Hasil cek jam kanan** (2026-12-14, `reports/watch_check/kanan_20261214_155609.json`): channel palm 2, jempol 7, telunjuk 6,
   > tengah 5, manis 4, kelingking 3 (urutan terbalik; goyang jari 8–22× lebih besar dari sensor lain); `AXIS_MAP` identitas
   > benar untuk keenamnya; tombol, OLED, DFPlayer OK; kalibrasi gyro OK. **Terbuka (Fase 4/5)**: sensor jempol terputar ±45° pada
   > sumbu tulangnya (kuku jempol menyamping) — tidak bisa dengan AXIS_MAP 90°; perlu koreksi pemasangan per sensor (mis. dari
   > pose kalibrasi + sumbu tekuk) agar frame jempol glove = frame jempol kontrak.
   > **BLE jam kanan → laptop** (2026-12-14, bleak): 757 frame / 15 s = 50,00 fps, 0 hilang, MTU 247. Nama tidak muat di paket
   > iklan (UUID 128-bit + flags + nama > 31 B) → firmware kini menaruh nama di scan response (belum di-flash); alat mencari
   > lewat UUID service + HELLO. **Prioritas berikutnya: kalibrasi accelerometer** — |a| palm diam 8,0 m/s² di satu posisi, 10,3 di
   > posisi lain (offset/skala per sumbu); di luar gerbang Mahony ±15 % koreksi kemiringan mati.
   > **Kalibrasi accelerometer** (disetujui user 2026-12-14): sekali per glove, offset + skala per sumbu chip, disimpan di NVS jam
   > **per channel TCA** (`acc_cal.cpp`, perintah serial `K <ch> o×3 s×3` / `K <ch> clear`, `r` = aliran mentah), diterapkan sebelum
   > fusi. Diukur dengan `tools/watch_check_gui.py --accel` (6 pose tangan, ellipsoid fit `watch_check.fit_accel`, cek ulang |a|).
   > Diuji: simulasi firmware (palm salah skala/offset + `K` → gravitasi tepat), GUI demo ujung-ke-ujung.
   > **Hasil di jam kanan** (`reports/watch_check/kanan_20261214_174509.json`): 5 sensor terkalibrasi & tersimpan (palm galat 1,39 →
   > |a| 9,72 saat dicek ulang; offset Z palm −2,16 m/s²); jempol dilewati (sumbu Z tak pernah cukup ke bawah karena roll ±45°).
   > Catatan: 6 pose = 6 parameter → sisa galat fit selalu 0; validasi sebenarnya = cek ulang di pose ke-7 (tambah pose miring nanti).
   > **DFPlayer jam kanan** (2026-12-14): VCC dari baterai lewat saklar → tanpa saklar ON (USB saja) modul mati total. Kabel D6→RX,
   > D7←TX benar; pin BUSY tidak terbaca (firmware otomatis pakai pesan "selesai" DFPlayer). Firmware menunggu modul siap 2 s,
   > melaporkan `[DFP] siap: N file`, alasan galat audio (BLE byte ke-4 + OLED), status di OLED saat menyala, `+`/`-` volume serial.
   > Suara berhasil keluar (volume 30). `0001.mp3` terlapor selesai < 1,5 s — cek isi/format file bila terdengar terpotong.
   > **Huruf DFPlayer + fw 1.1** (2026-12-16, diminta user): `tools/make_watch_audio.py` = TTS (edge-tts, suara
   > id-ID-GadisNeural; teks TTS = huruf kapital "K", dipilih user lewat `--compare`: suku kata "ka" dibaca "K-A") → `data/audio_sd/MP3/0101–0126.mp3` (mono 44,1 kHz
   > 128k, tanpa ID3, hening TTS dipangkas, 150 ms hening di depan, loudness rata + 9 dB dengan limiter; volume bawaan DFPlayer 28 — 22 "sangat pelan", 30 pecah, 26 kecil; `+`/`-` serial ±1; disetujui user 2026-12-16) + pratinjau `reports/audio/`. Firmware 1.1:
   > tanpa pin BUSY tiap trek dulu menunggu 1,5 s (ejaan ±1,5 s/huruf) → kini hanya trek pertama; pesan "selesai" ganda < 200 ms
   > setelah PLAY diabaikan (dulu memotong huruf berikutnya); perintah serial `p CILV` / `p 101`. Simulasi varian `RIGHT_NOBUSY`.
   > **Tangan 3D di browser** (`tools/watch_hand_web.py`, diminta user 2026-12-14 karena plot matplotlib membingungkan): server stdlib +
   > SSE, gambar kanvas 2D berbayang (tanpa library/internet), tombol Kalibrasi/Selesai, panel tekukan; sumber sama dengan watch_hand3d.
   > **Tampilan tangan 3D** (`tools/watch_hand3d.py`, model `signova/hand_model.py`, diminta user 2026-12-14): USB / `--ble` / `--demo`
   > / `--replay`; palm terukur penuh, tiap jari satu ruas terukur, ruas lain perkiraan (proksimal 0,5×, distal 1,3× vektor rotasi).
   > Teruji melawan firmware simulasi (telunjuk 90° tergambar 90°).
   > **Temuan penting (2026-12-14, rekaman `data/glove/raw/uji_gerak.csv`): heading tiap sensor berbeda.** Tiap fusi sensor punya
   > yaw sendiri (tanpa magnetometer). Kalibrasi pose datar lama hanya menyerap selisih itu di pose datar; saat tangan diputar
   > (sisi jempol ke atas) sumbu Z dunia = sumbu engsel jari → selisih heading muncul sebagai **tekuk palsu (−85°)**. Sensor & firmware
   > benar (laju & arah putar semua sensor cocok, korelasi ≥ 0,99; tanda gyro cocok dengan accel). **Perbaikan** di
   > `watch.PoseCalibration`: tiap jari diselaraskan dulu ke heading palm (twist sumbu Z dari pose kalibrasi), baru q_rel/q_rel_ref.
   > Hasil rekaman: tekuk palsu saat diputar 85° → ≤ 21° (sisa: bias gyro belum terkalibrasi saat rekaman, "G?"; dan komponen yaw
   > salah-pasang sensor tak terpisahkan dengan 1 pose — pose kalibrasi ke-2, mis. sisi jempol ke atas, bisa jadi perbaikan lanjutan).
   > **App (Dart) wajib memakai kalibrasi yang sama** (port `PoseCalibration`). Test: `test_pose_calibration_aligns_sensor_headings`.
   > **Pelacak drift heading** (`PoseCalibration.track`, dipanggil `GloveMonitor` tiap frame; 2026-12-14): saat palm datar
   > (|Z palm · Z dunia| ≥ 0,85), sudut menyamping jari (telunjuk–kelingking, bukan jempol) ditarik ke 0 dengan τ = 5 s lewat heading
   > jari. Uji drift 1°/s: tanpa 58° → dengan ≤ 10°; mati saat tangan miring. Batasan: abduksi sungguhan yang ditahan lama ikut
   > tertarik ke 0. App juga harus memakainya.
   > **Status jam kanan (disimpan 2026-12-14, diserahkan ke teknisi):** firmware Mahony terpasang (kalibrasi accel NVS ch2–6,
   > DFPlayer OK, BLE OK). **MPU jempol mati**: TCA ch7 kosong saat boot & scan (tidak ada 0x68/0x69), LED modul menyala → daya ada,
   > dugaan kabel SDA/SCL (SD7/SC7 ↔ MPU) putus/solderan lepas, kemungkinan di sendi jempol. Sensor lain OK. Catatan teknisi:
   > `docs/catatan_teknisi_jam_kanan.md`. Setelah diperbaiki: tidak perlu flash (firmware menyambung ulang tiap 200 ms); cek `c`
   > (ch7 harus berisi 0x68), lalu kalibrasi accel jempol (`watch_check_gui.py --accel`). Jam kiri belum di-flash.
   > **Pengenal dengan glove kanan** (2026-12-15, diminta user; jempol sudah hidup lagi): `realtime glove` (env `.venv`;
   > USB bawaan / `--ble` / `--replay` rekaman watch_serial / `--demo`). `GloveStream` = GloveMonitor + PoseCalibration
   > (kalibrasi datar otomatis 2 s setelah mulai, `c` ulang) → `Frame` kontrak; waktu dari seq (20 ms/frame). Bawaan: kata
   > `phase3_combined/cnn27`, huruf `one10` (tangan kanan saja). Model belum pernah melihat data glove → hasil indikatif.
   > Test `test_glove_stream_calibrates_then_emits_contract_frames`. Hasil uji user: **tidak akurat** → fine-tune.
   > **Perekam kata** (2026-12-15; keputusan user: kata dulu, 32 kata WL, satu orang (user), tanpa webcam dulu, data/model
   > lama jangan dihapus): `tools/recorder.py --person p01 [--ble]` (jendela OpenCV, SPASI mulai/selesai, u batal, n lewati,
   > c kalibrasi; blok acak 32 kata × `--reps` + `--idle` percobaan idle 20 s). Logika `signova/glove_data.py`:
   > `data/glove/raw/<sesi>.csv` (semua frame jam, format watch_serial, bisa `--replay`) + `.json` (log, kalibrasi),
   > `data/glove/words/<sesi>_NNN.csv` (skema kontrak, source=glove) + `_manifest.csv` (kolom `word`, langsung terbaca
   > `dataset.load_clips`). Rentang isyarat = segmentasi gerak yang sama dengan `WordRecognizer` (menjawab pertanyaan terbuka
   > Fase 3 untuk data glove: latih dari potongan yang sama dengan runtime). Test `tests/test_glove_data.py`.
   > **Satu tangan dulu** (keputusan user 2026-12-15: user hanya bisa/hafal isyarat satu tangan; jam kiri masih dikerjakan):
   > `wl_bisindo.TWO_HAND` = Bagaimana, Motor, Rumah, Teman (kiri terangkat 69–97% rentang isyarat; kata lain ≤ 4%),
   > `ONE_HAND` = 28 kata lain. Perekam bawaan `--words one-hand`; `realtime glove --vocab one-hand` (bawaan) membatasi
   > keluaran kata ke 28 kata itu (`VocabMask`, kelas lain diberi prob. 0).
   > `train.py --mode finetune` **belum** dibuat (Fase 5, setelah rekaman pertama ada).
   > **Huruf dulu, bukan kata** (keputusan user 2026-12-15: user hanya hafal huruf; glove kanan → 10 huruf satu tangan
   > CEIJLORUVZ). `tools/recorder.py` bawaan `--kind letter` (10 ulangan/huruf + 3 idle; SPASI → bentuk huruf → tahan, berhenti
   > sendiri 4 s; J/Z: gerak lalu tahan pose akhir) → `data/glove/letters/` + `_manifest.csv` (rentang diam terpanjang, aturan
   > diam = `LetterRecognizer`; bad jika < 0,5 s). Sampel latih = rata-rata pose tiap jendela diam 0,3 s (= cara runtime).
   > **Fine-tune huruf** `python -m signova.letters_finetune`: dari `mlp_one10.pt` (bobot + normalisasi tetap), lr 1e-4, 60 epoch,
   > 30% data lama (foto + idle WL), augmentasi glove ringan; evaluasi per sesi (≥ 2 sesi, kalau tidak per klip) vs base & scratch;
   > model `models/letters_glove/mlp_one10_ft_<stamp>.pt` + salinan `mlp_one10_ft.pt` (model lama tak disentuh), laporan
   > `reports/letters_glove/<stamp>/`. `realtime glove` bawaan mode huruf + model ft bila ada. Diuji dengan data glove tiruan
   > (base 0,87 → ft 0,997; tidak bermakna untuk glove asli).
   > **Sesi glove asli pertama** (2026-12-16, `p01_20261215_235129`: 103 klip ok, 0 frame hilang): model lama (base) huruf 0,21
   > (73% jadi idle; hanya E & V benar) → cocok dengan laporan user "tidak akurat"; ft 1,00 per klip dalam sesi yang sama
   > (optimistis, klip satu sesi hampir identik). Model `models/letters_glove/mlp_one10_ft_20261216_001214.pt`. Perlu sesi ke-2
   > (glove dilepas–pasang) untuk angka jujur; idle baru 3 klip.
   > **Dua jam sekaligus** (diminta user 2026-12-16 setelah jam kiri jadi): `watch.mirror_frame` = jam kiri → tangan kanan cermin
   > (q (w,−x,y,−z), gyro (−x,y,−z), acc (x,−y,z); setara cermin kamera-x data latih; diuji geometri + konsistensi gyro).
   > `GloveSource(left=usb|ble|replay|demo)`: GloveStream per tangan (kiri dicermin sebelum kalibrasi), dua BLE dalam SATU loop
   > asyncio (`_ble_watches`), dua USB wajib `--port`/`--port-left`; frame kanan membawa `q_left` terakhir bila kiri terkalibrasi
   > & segar (< 0,25 s). `realtime glove --left ble` → model `two26` (ft `models/letters_glove/mlp_two26_ft.pt` bila ada).
   > Perekam `--left ble`: bawaan 16 huruf dua tangan, kolom `left_*` di CSV klip, mentah kiri `raw/<sesi>_L.csv` (tak dicermin),
   > manifest `left_frac` (huruf dua tangan bad bila kiri < 50% tahan; manifest lama ditingkatkan otomatis). Fine-tune
   > `letters_finetune --set two26` (klip jam kanan saja = kiri absen). Diuji: replay dua rekaman, data tiruan, test 66 lulus.
   > **Belum dicoba dengan dua jam asli** (jam kiri ke laptop lewat BLE juga belum pernah).
   > **Fine-tune two26 dengan glove asli** (2026-12-16): sesi dua tangan p01_20261216_074818 (40 klip), _092742 (8), _222033 (166).
   > Semua sesi, evaluasi per sesi: huruf dua tangan 0,28–0,33 per klip (banyak → "S"): pose huruf sama bergeser 60–130° antar
   > sesi (dalam sesi ±13°). Penyebab yang terlihat: kalibrasi pose otomatis kiri saat palm miring 21–35°, di _222033 kalibrasi kiri
   > saat tangan bergerak (gyro 5,8 rad/s); kanan juga bergeser 60–70° (manis/kelingking/jempol), sebab belum pasti.
   > **Keputusan user: sesi pagi (_074818, _092742) tidak dipakai.** `letters_finetune` kini punya `--session`/`--exclude-session` dan
   > `--folds auto|session|clip`. Dengan sesi malam saja (_235129 satu tangan + _222033 dua tangan, `--folds clip`, satu sesi per
   > kelompok huruf → **optimistis**): huruf ft 0,933 per jendela / 0,937 per klip (scratch 0,961 / 0,963; base 0,20), idle ft 0,91;
   > terlemah P 0,69, B 0,70, Q 0,73, M 0,76, X 0,82. Model `models/letters_glove/mlp_two26_ft_20261216_225143.pt` (= `mlp_two26_ft.pt`,
   > dipakai `realtime glove --left ble`); belum diekspor ke app. Saran terbuka: cek kualitas kalibrasi di perekam (diam & palm < 15°).
   > **Huruf satu tangan + tangan kiri istirahat** (pertanyaan user 2026-12-16): huruf satu tangan direkam dengan jam kanan saja
   > (kiri absen); dengan dua jam, tangan kiri istirahat ala user (klip idle _222033) **100% dianggap aktif** (tidak menggantung) →
   > model di atas jatuh 100% → 42% (C 1%, L 12%, Z 13%; → S/idle/Q). Perbaikan (`letters_finetune.with_left_rest`, bawaan two26,
   > `--no-left-rest` mematikan): tiap epoch 50% jendela huruf satu tangan tanpa kiri diberi tangan kiri istirahat asli (kiri dari
   > jendela idle glove dua jam di data latih); evaluasi baru `one_hand_left_rest` (kiri istirahat dari idle lipatan uji),
   > `one_hand_left_rest.csv`. Hasil (sesi malam, per klip, optimistis): skenario kiri istirahat base 0,05 → **ft 0,94** (scratch 0,98);
   > huruf keseluruhan ft 0,944 per klip, idle 0,94. Model `mlp_two26_ft_20261216_230251.pt` (= `mlp_two26_ft.pt`). Batasan: pose
   > istirahat hanya dari 9 klip idle satu sesi; cara istirahat lain (menggantung = dianggap absen, di pangkuan, di meja) belum terekam.
   > **Perekam untuk sesi berikutnya** (diminta user 2026-12-17): (1) **cek kualitas kalibrasi pose** `watch.CAL_LIMITS` (palm miring
   > ≤ 15° dari accelerometer palm, gyro palm ≤ 0,5 rad/s, gerak jari relatif palm ≤ 10°), `calibration_quality` / `GloveMonitor(cal_limits=)`;
   > `GloveStream` (perekam & `realtime glove`) menolak dengan alasan dan mencoba lagi tiap 0,5 s (tanpa batas bila belum ada kalibrasi,
   > maks. 3 kali untuk kalibrasi ulang → kalibrasi lama dipakai); alat lain (viewer, GUI cek) tanpa batas. Kalibrasi sesi pagi (kiri
   > miring 21–35°) dan kiri _222033 (bergerak) akan ditolak. Log sesi menyimpan `quality_R/L` & jumlah penolakan. **App (Dart) perlu
   > aturan yang sama** (belum). (2) **posisi istirahat tangan kiri** `glove_data.LEFT_REST_POSES` (pangkuan, meja, perut, gantung),
   > `left_rest_plan`: huruf satu tangan & idle dengan dua jam bergiliran posisi tiap ulangan, ditampilkan di layar, kolom manifest
   > `left_rest` (manifest lama ditingkatkan otomatis). (3) `--letters satu|dua|semua`. Perintah sesi berikutnya:
   > `tools/recorder.py --person p01 --ble --left ble --letters satu --reps 8 --idle 8`. Test: 72 lulus (watch_tools, realtime,
   > glove_data, letters); uji jalur perekam tanpa GUI dengan jam demo kanan+kiri OK.
   > **Sesi perekam baru** (17/12, `p01_20261217_002300` 28 klip, `_003110` 31 klip: huruf satu tangan, dua jam, kiri istirahat
   > bergiliran pangkuan/meja/perut/gantung, kalibrasi lolos cek: miring 2–14°; `_002129` & `_004618` kosong). **Uji jujur** model
   > two26 ft sebelumnya (belum melihat sesi ini): huruf satu tangan **0,37 per klip** (model foto 0,04); "gantung" tetap dianggap kiri
   > aktif 72% → angka 0,94 dalam-sesi terlalu optimistis. **Fine-tune ulang** (sesi _235129, _222033, _002300, _003110; tanpa sesi pagi),
   > evaluasi per sesi satu tangan (sesi dua tangan selalu dilatih): _002300 **0,73**, _003110 **0,54**, _235129 0,86 per klip; idle 1,00.
   > Lemah: R 0 di kedua sesi baru (→ O/U), O & C tidak stabil, I. Model `mlp_two26_ft_20261217_005622.pt` (= `mlp_two26_ft.pt`).
   > Laporan bawaan `reports/letters_glove/two26_20261217_005622` mencampur lipatan "sesi dua tangan diuji tanpa contoh dua tangan" →
   > abaikan angka gabungannya. Huruf dua tangan: baru 1 sesi layak → akurasi jujur belum terukur (perlu sesi `--letters dua`).
   > **Sesi 17/12 pagi** (`p01_20261217_063929`: R/O/C/I × 8 + kiri istirahat bergiliran, 35 klip; `_064624`: 16 huruf dua tangan × 5,
   > 83 klip; cek kalibrasi menolak kanan 13× / kiri 18× sebelum diterima). Kini tiap kelompok huruf ≥ 2 sesi → `letters_finetune`
   > evaluasi per sesi bermakna; baru: `per_session.csv` (per sesi uji × kelompok, per klip, kolom `ada_contoh_latih`). Hasil jujur
   > (6 sesi, tanpa sesi pagi 16/12), ft / scratch per klip: satu tangan _235129 0,88/0,87, _002300 0,73/0,69, _003110 0,64/0,61,
   > _063929 (ROCI) 1,00/1,00; dua tangan _222033 0,46/0,53 (latih hanya 5/huruf dari _064624), _064624 0,69/0,73; idle 1,00 per klip
   > (per jendela ft 0,83, scratch 0,92); satu tangan + kiri istirahat ft 0,74 / scratch 0,81. Terlemah (ft): P 0,00 (→ D/S/idle),
   > H 0,05 (→ U/V/W/Y), M 0,25 ↔ N 0,35, B 0,41 & F 0,47 (→ idle), U 0,48 (→ R). Scratch ≥ ft di hampir semua ukuran (satu seed).
   > Model `mlp_two26_ft_20261217_070000.pt` (= `mlp_two26_ft.pt`, versi ft). Laporan `reports/letters_glove/two26_20261217_070000/`.
   > **Uji langsung ft vs dari nol** (diminta user 2026-12-17): `letters_finetune --final finetune|scratch|both` (+ `--skip-eval` = hanya
   > model akhir); versi dari nol tersimpan `mlp_two26_scratch_20261217_070557.pt` (= `mlp_two26_scratch.pt`, normalisasi sendiri,
   > data sama: 6 sesi). `realtime glove --ble --left ble` bawaan tetap ft; `--letter-model models/letters_glove/mlp_two26_scratch.pt`
   > untuk versi dari nol. **Keputusan user (setelah coba langsung): fine-tune dipakai di app.**
   > **App**: `export_onnx --letters-only --check` (two26_glove ORT vs torch 4,8e-7) → `export_app_assets` → `app/assets/models/
   > letters_two26_glove.onnx` (dari `mlp_two26_ft.pt`, 6 sesi glove); app memakainya otomatis saat dua jam tersambung. Test app
   > diperbarui (model dua tangan glove kini terbundel; kasus cadangan "model glove dua tangan hilang → letters_two26" ditambah):
   > `flutter test` 107 lulus.
   > **Cek kalibrasi di app** (diminta user 2026-12-17): `app/lib/watch/pose_calibration.dart` `CalLimits`/`calibrationQuality`/
   > `calibrationProblems` (port `watch.py`), `WatchStream(calLimits:)` tolak + coba lagi 0,5 s (tanpa batas sebelum kalibrasi pertama,
   > maks. 3 untuk kalibrasi ulang → yang lama dipakai), `calQuality`, `calRejected`; pesan tampil di kartu Kalibrasi layar Glove.
   > Kesetaraan: `tools/export_watch_fixtures.py` kini juga merekam `rej` & kualitas per frame dan sesi ke-3 `stream_tilted` (mulai
   > miring 30°); derau palm sintetis 0,3° → 0,1° per frame (0,3° memberi gyro palsu > 0,5 rad/s). Dart = Python (selisih ≤ 4e-14;
   > kalibrasi ulang di sesi kanan/kiri kini ditolak karena jari mulai menekuk → `cal_version` akhir 1). Tes baru Python & Dart: miring
   > ditolak lalu diterima, kalibrasi ulang menyerah setelah 3 kali. `flutter test` 112 lulus. Versi app 1.0.1+2. APK
   > `dist/signova-1.0.1_2-arm64.apk` (56 MB) & `-arm32.apk` (46 MB), berisi `letters_two26_glove`, tanpa klip replay. Belum dicoba di HP.
   > **Revisi kalibrasi "selalu ditolak tidak diam"** (revisi yang diterima user, 2026-12-17): dari 46 jendela yang ditolak di rekaman asli,
   > 36 karena miring (20 dengan tangan diam sempurna, miring 16–20°; pose datar alami terbaca 9–20°). Kini (Python `watch.GloveMonitor` /
   > `realtime.GloveStream` = Dart `WatchStream`): **jendela bergeser** 1 s dicek tiap 0,1 s (`CAL_CHECK_EVERY`), diterima begitu lolos,
   > alasan tampil langsung; kalibrasi pertama mencari tanpa batas, kalibrasi ulang menyerah setelah 8 s (kalibrasi lama dipakai);
   > gyro & gerak jari = **persentil-90** (`robust_max`); batas miring **25°** (miring saat kalibrasi tidak masuk fitur). Replay rekaman
   > asli: diterima 3,0 s (= jeda 2 s + 1 s) di 10/12 aliran (dulu s.d. 33–43 s). Python 81 test, `flutter test` 119 lulus (masuk APK 1.0.3).
   > **Pelacak drift engsel** (2026-12-17, laporan user: huruf tak terbaca setelah lepas-pasang): antar sesi telunjuk/tengah stabil,
   > manis/kelingking/jempol bergeser 50–78°, sebagian besar arah sumbu tekuk → **heading jari hanyut** dalam sesi (manis `_002300`
   > +80° → −159°, kelingking `_003110` +78° → −34°), tak terkoreksi karena pelacak lama butuh jari lurus & palm datar. Kini
   > `PoseCalibration.drift_mode = "hinge"` (Dart `driftMode`): sumbu engsel jari (Y sensor, tak berubah saat menekuk) ditarik ke Y palm
   > di sekitar Z dunia (τ 5 s), juga saat jari terlipat & palm tegak (kecuali Y palm ≥ 0,87 vertikal); jempol tetap tak dilacak.
   > Replay 4 sesi (kalibrasi sama): beda antar sesi manis 67 → 43°, kelingking 48 → 40°, telunjuk 18 → 14°; nearest-centroid antar sesi
   > +7–11 poin. Dart = Python 3e-14. Jempol (roll ±45°) masih terbuka.
   > **Klip & model dibangun ulang** (diminta user 2026-12-17): `tools/rebuild_glove_letters.py` memutar ulang `data/glove/raw` lewat
   > `GloveStream` versi kini (kalibrasi bergeser + engsel), memotong klip di waktu log, kiri diselaraskan per sesi lewat arah gravitasi
   > telapak kiri vs klip lama (galat 0,2–0,3°) → `data/glove_hinge/letters` (446 klip, semua ok; `data/glove` tak disentuh).
   > `letters_finetune --set two26 --glove data/glove_hinge --models models/letters_glove_hinge --reports reports/letters_glove_hinge`
   > (6 sesi sama) → `models/letters_glove_hinge/mlp_two26_ft_20261217_221326.pt` (= `mlp_two26_ft.pt`). Per sesi uji, per klip, ft lama → baru:
   > satu tangan _235129 0,88 → 0,84, _002300 0,73 → 0,58, _003110 0,64 → 0,79, _063929 1,00 → 1,00; dua tangan _222033 0,46 → 0,65,
   > _064624 0,69 → 0,83; keseluruhan huruf 0,67 → **0,76**, idle 0,83 → 0,89, satu tangan + kiri istirahat 0,74 → 0,73. Terlemah: H 0,38,
   > M 0,34, P 0,37, U 0,39, Z 0,58. one10 juga dilatih ulang (6 sesi, `--skip-eval`) → `mlp_one10_ft_20261217_223817.pt`.
   > **Bawaan sejak 2026-12-17 (keputusan user)**: `realtime.GLOVE_LETTER_DIR` & `export_onnx.GLOVE_DIR` = `models/letters_glove_hinge`
   > (folder lama `models/letters_glove` tetap disimpan); app `letters_{one10,two26}_glove.onnx` dari model baru (ORT vs torch ≤ 7,8e-7).
   > App 1.0.3+4: kalibrasi bergeser + pelacak engsel + model baru; `flutter test` 119 lulus; APK `dist/signova-1.0.3_4-arm{64,32}.apk`.
   > **Istilah perangkat di app** (keputusan user 2026-12-17): teks yang dilihat pengguna tidak lagi memakai "glove" / "jam": per tangan
   > = **wristband** (Wristband kanan/kiri, Hubungkan wristband), perangkat keseluruhan = **smart ring & wristband**, mode simulasi =
   > **perangkat tiruan**. Hanya teks app; nama kode, folder data, kolom CSV `source=glove`, nama model, dokumen & alat laptop tetap.
   > App 1.0.4+5 (= 1.0.3 + istilah baru + petunjuk kalibrasi ±1 detik): `flutter test` 119 lulus; APK `dist/signova-1.0.4_5-arm{64,32}.apk`.
   > **Huruf langsung diucapkan** (permintaan user 2026-12-17): `AppSettings.speakLettersNow` (bawaan nyala; Pengaturan › Suara
   > "Ucapkan huruf langsung"): tiap huruf diucapkan saat dikenali, diantrekan (`Speaker.speak(queue:)` → jam PLAY `append`,
   > TTS `setQueueMode(1)`; kata tetap memotong), tanpa kartu per huruf, huruf tingkat Hold tidak diucapkan; ejaan selesai → kata
   > dicatat tanpa diucapkan ulang (Hold bila ada huruf ragu). Cara lama tetap ada bila dimatikan. Spesifikasi §4.3 diperbarui.
   > Firmware tidak berubah (append saat diam sudah memutar). `flutter test` 117 lulus. Versi app 1.0.2+3: `dist/signova-1.0.2_3-arm64.apk`
   > (+ arm32), juga berisi cek kalibrasi & `letters_two26_glove`. Belum dicoba di HP.
   > **Jam kiri = 3 × ESP32-C3, BLE antar-ESP** (keputusan user 2026-12-16; menggantikan desain kiri TCA, yang dihapus dari
   > firmware): tiap ESP 2 MPU6050 (AD0 GND 0x68 / 3V3 0x69), tanpa layar/tombol/speaker, VCC/GND menyatu (satu baterai),
   > pin ESP tidak bisa disolder lagi → tanpa kabel data. ESP-A/ESP-B (`node_main.cpp`, nama `Signova-LA`/`-LB`) kirim register
   > mentah 100 Hz (2 sampel/paket, `node_proto.h`) ke ESP utama (`nodes.cpp`: BLE central ke 2 node + peripheral ke HP);
   > fusi, kalibrasi gyro/accel, perintah serial tetap di ESP utama → **FramePkt ke HP sama dengan jam kanan** (app/alat tak berubah).
   > Penyelarasan waktu: sampel node dipetakan ke jam ESP utama (`ClockMap`), frame = waktu *sekarang − 100 ms*
   > (`NODE_FRAME_DELAY_MS`), keenam sensor diinterpolasi ke waktu itu (tanpa ini galat jari s.d. 17° di simulasi); `i` menampilkan
   > % data terlambat untuk menyetel jeda. Channel ch0/1 = ESP utama 0x68/0x69, ch2/3 = ESP-A, ch4/5 = ESP-B; bawaan palm+jempol di
   > ESP utama, telunjuk+tengah ESP-A, manis+kelingking ESP-B (**TODO(user)**: cek uji goyang). Board **ESP32-C3 Super Mini**, MPU di pin
   > berlabel SDA = GPIO8 / SCL = GPIO9 (user 2026-12-16; GPIO8 = LED bawaan & strapping, GPIO9 = BOOT → LED status tidak dipakai). Build `./build.sh hub|nodeA|nodeB`. Simulasi PC:
   > ESP utama 23/23 (BLE tiruan berlatensi, paket hilang, ESP-B putus–sambung), node 8/8; kanan tetap 33/33; host 81.
   > Batasan: sambung ulang saat tangan berakselerasi → galat heading jari (14° pada 2,5 m/s², sama seperti jam kanan) sampai
   > kalibrasi pose ulang. Cadangan kode sebelumnya: `backups/2026-12-16_sebelum_kiri_3esp/`.
   > **Flash pertama ESP utama (2026-12-16)**: crash (Guru Meditation di `ble_gap_update_timer`) begitu ESP-A tersambung = **bug
   > NimBLE-Arduino 2.5.1 (juga 2.6.0)**: array data-length berukuran MAX_CONNECTIONS+1 = 4 diindeks langsung dengan conn_handle;
   > C3 memberi handle 3–4 → `g_max_tx_time[4]` menimpa `ble_gap_update_entries`. Ditambal di library global dengan
   > `firmware/patch_nimble.py` (64 slot + cek batas; `--check`/`--revert`; `build.sh` menolak build bila belum ditambal; perlu
   > dijalankan ulang setelah library diperbarui). Setelah tambalan: ESP-A (handle 3) & ESP-B (handle 4) tersambung, 6 sensor OK
   > saat boot, kalibrasi gyro OK untuk keenamnya, ±50 paket/s per node, 0 sampel hilang, 0% data terlambat (jeda 100 ms).
   > ESP-A/B masih firmware sebelum tambalan → flash ulang.
   > **Cek GUI jam kiri** (2026-12-16, `reports/watch_check/kiri_20261216_063004.json`): di tiap ESP 0x68/0x69 tertukar dari tebakan →
   > `SENSOR_TCA_CH = {1,0,3,2,5,4}` (palm = ESP utama 0x69, jempol 0x68, telunjuk = ESP-A 0x69, tengah 0x68, manis = ESP-B 0x69,
   > kelingking 0x68; goyang 6,6–12×). AXIS_MAP identitas kecuali **jempol `{1,-3,2}`** (terpasang ±58° roll pada sumbu tulang, sisa ±32°,
   > masalah terbuka sama seperti jempol kanan). Pose C dilakukan dengan sisi jempol ke atas (keenam sensor konsisten terbalik) →
   > hanya pemeriksaan, tidak dipakai. Kalibrasi accel 6 channel tersimpan di NVS ESP utama (cek ulang |a| 9,79–9,84). Simulasi kini
   > memodelkan chip terpasang sesuai AXIS_MAP; hitungan "terlambat" tidak lagi memasukkan putus koneksi (≥ 150 ms). Sudah di-flash &
   > dicek: boot 6 sensor sesuai urutan baru, kalibrasi accel terbaca, 0% terlambat. Belum: sambungan ke HP/laptop (3 koneksi BLE).
   > **Cek ulang 2026-12-16 22:09** (`kiri_20261216_220903.json`, ESP utama sudah fw 1.1; ESP-A kini board lain, MAC
   > `44:b1:76:19:7d:d2`, dulu `d8:3b:da:25:92:aa`; ESP-B tetap `f0:f5:bd:fd:cb:56`): goyang 5–25× → urutan & AXIS_MAP sama dengan
   > config (tak ada perubahan); kalibrasi accel diulang & tersimpan (cek |a| palm 9,63, jempol 9,61, lainnya 9,81–9,86). Pose C lagi
   > dengan sisi jempol ke atas (hanya pemeriksaan).
2. `tools/recorder.py`: pilih label → rekam → hitung `q_rel` + kalibrasi → simpan CSV
   sesuai skema (`source=glove`); opsi merekam webcam sinkron.
3. Validasi: bandingkan sudut tekuk dari glove vs dari video webcam untuk gerakan yang sama.

**Selesai jika:** plot glove vs video untuk telunjuk sejalan menurut user.

### Fase 5 — Fine-tune, evaluasi, real-time
1. `train.py --mode finetune`: lr 1e-4, campur 20–30% data virtual, opsi bekukan lapisan awal.
2. Evaluasi leave-one-signer-out pada data **glove**; bandingkan dengan/tanpa pretrain.
3. `realtime.py`: sliding window 2 s / step 0,25 s, voting, ambang confidence, kelas idle.
4. Export ONNX (untuk aplikasi web) dan opsional TFLite int8 (ESP32-S3).
> **Export ONNX dikerjakan lebih awal (2026-12-08, diminta user):** `signova/export_onnx.py` → `models/onnx/`
> (`letters_{one10,all26,two26}.onnx`, `words_{phase3,phase3_combined}_{cnn27,cnn30}.onnx` + `.json` kelas & layout).
> Masukan = fitur mentah (normalisasi & softmax di dalam graf); kata = rata-rata 5 model LOSO dalam satu graf. Opset 18,
> batch dinamis. Selisih vs PyTorch ≤ 4e-7 (`--check`, `tests/test_export_onnx.py`). Fitur, gating, dan ambang tetap di luar graf.
> **App** (disetujui user 2026-12-08): **Flutter, Android saja** (iPhone tidak didukung; PWA ditinggalkan karena BLE di latar
> belakang). Konsep alur dari signova-id.web.app (Speak/Confirm/Hold, papan, kamus) + mode huruf/kata/otomatis (wasit diport ke Dart).
> Spesifikasi `docs/spesifikasi_app.md` (keputusan terbuka di §9). Koneksi glove: usulan BLE + serial USB, belum masuk kontrak Fase 4.
> **M0 selesai** (2026-12-08): `app/` kerangka layar, Speak/Confirm/Hold + ejaan (`lib/state/talk_controller.dart`), papan, kamus,
> pengaturan, glove tiruan (tombol simulasi); `flutter test` 24 lulus. Belum: ONNX/replay (M1), port pengenal (M2).
> **Desain app** (arah dipilih user 2026-12-08, hasil belum dinilai): gaya demo signova-id.web.app — latar #F0F4FA, permukaan timbul (neumorphic),
> gradasi biru #2F7BFF→#1646D6, aksen cyan, font Plus Jakarta Sans + JetBrains Mono (dibundel, OFL), tab bar mengambang,
> layar Bicara = chat dua arah + sheet konfirmasi. Token & komponen: `app/lib/ui/`. Tab: Beranda, Bicara, Papan, Kamus, Lainnya
> (riwayat di Lainnya). Pratinjau tanpa HP: `cd app && flutter test screenshots --update-goldens` → `app/screenshots/out/`
> (renderer test tidak menggambar blur bayangan). Font subset latin: hindari glyph seperti ≥ → di teks UI.
> **M1** (2026-12-08): `tools/export_app_assets.py` → `app/assets/models/` (4 ONNX: letters one10/two26, words combined
> cnn27/cnn30 + `.json` + `parity.json` acuan Python) dan `app/assets/replay/` (32 klip kata WL + 26 huruf CAPSI, git-ignored,
> hanya build pengembangan). Alur: `signova.export_onnx` → `tools/export_app_assets.py` → build app. App: `flutter_onnxruntime`
> (ORT 1.28), `lib/ml/` (meta, classifier, parity), `lib/sources/` (CSV, replay = port `build_replay_stream`, sama dengan
> Python < 1e-9 pada fixture sintetis), kosakata dari JSON model. Cek ONNX di HP: Lainnya › Pengembang › Cek model
> (lulus: selisih < 1e-4 & kelas teratas sama) — **belum dijalankan di HP** (APK belum dibuild: lisensi Android SDK belum
> diterima, `flutter doctor --android-licenses`). `flutter test` 39 lulus.
> **M2** (2026-12-08): pengenal diport ke Dart `app/lib/recognition/` (features, motion, recognizers = Letter/Word/Auto
> baris per baris dari `realtime.py`, engine = sumber frame → pengenal sesuai mode → Speak/Confirm/Hold). Kesetaraan:
> `tools/export_app_assets.py` merekam aliran replay (10 huruf, 6 kata signer3, campuran) lewat pengenal Python + setiap
> panggilan model (fitur & probabilitas) → `app/test/fixtures/recognizer/` (git-ignored); Dart menghasilkan fitur identik
> dan kejadian sama (waktu 1e-9, conf 1e-6). Wasit juga diuji 400 skenario acak sintetis (`test/fixtures/arbiter_cases.json`)
> + port 7 test wasit Python; uji mutasi: semua parameter wasit/huruf/kata tertangkap. Ejaan di layar: huruf digabung bila
> tahan berikutnya mulai < 2 s setelah huruf sebelumnya; ditutup setelah 2 s + tahan + tunda wasit tanpa huruf tertunda.
> Belum: Hold otomatis saat isyarat baru dimulai (glove ikut bergerak saat menekan YA di HP), uji di HP. `flutter test` 56 lulus.
> **Replay huruf** (perbaikan 2026-12-08, laporan user "huruf sering salah"): aset awal hanya berisi tangan kanan CAPSI, jadi 16 huruf
> dua tangan tak terkenali (Python pun 9/26). Kini `assets/replay/letters/<L>.csv` = kanan + kolom `left_*` (CSV kiri CAPSI,
> sudah dicermin; diselaraskan dengan waktu video, sampel terdekat ≤ 30 ms); replay membawa `Frame.qLeft` hanya di frame klip.
> Python: mode Huruf 24/26, Otomatis 24/26 + 3 kata sisipan (Menulis, Teman ×2). Fixture `letters2` menguji jalur dua tangan.
> **M1 & M2 dicek user di HP** (2026-12-08): APK jalan, Cek model dan replay huruf/kata sudah dicoba. M3 disetujui user.
> **M3** (2026-12-08): riwayat tersimpan (`lib/state/history.dart`, SharedPreferences JSON, sesi = sampai "Percakapan baru",
> maks. 100; layar `screens/history_screen.dart`: daftar, baca, salin, hapus); isyarat baru saat kartu Confirm terbuka →
> kartu Hold (tanpa antrean); keluaran yang gerakannya 1,5 s sebelum–0,5 s sesudah sentuhan YA/BUKAN dibuang (tangan meraih HP);
> gelembung ejaan: hapus huruf / selesai; kartu ejaan: "Ubah ejaan" (timer berhenti, dihitung koreksi). Keputusan §9 no. 1–3:
> Otomatis, keyakinan saja (selisih juara 1–2 tak berarti dengan softmax), 4 s / 3 kandidat. `flutter test` 69 lulus. Belum dicoba di HP.
> **M4** (2026-12-09, diminta user langsung setelah M3): lawan bicara → teks (`speech_to_text` 7.5, `lib/services/listening.dart`
> + `state/listen_controller.dart`; izin RECORD_AUDIO/INTERNET; teks sementara tampil langsung, kalimat final masuk chat + getar;
> TTS dihentikan saat mendengar; galat → pesan Indonesia + "Ketik"; Pengaturan "Dengarkan hanya offline" = `onDevice`, keputusan
> §9.7 tetap terbuka). Latihan (`state/practice.dart`, `screens/practice_screen.dart`): pengenal percakapan dijeda, pengenal
> huruf/kata khusus, keluaran pertama ≤ 8 s menentukan; sumber Glove (M5) / Contoh (klip replay isyarat itu + tahan 1,2 s) /
> Simulasi; skor per isyarat di SharedPreferences. Cek Python mode Contoh: kata 32/32, huruf 24/26 (H tak terbaca, R→U).
> Video acuan kamus belum (§9.5). `flutter test` 83 lulus. Belum dicoba di HP.
> **Suara lewat jam (DFPlayer)** (disetujui user 2026-12-15): suara utama = speaker jam kanan, TTS HP hanya cadangan (jam tak
> tersambung / gagal putar). DFPlayer hanya memutar rekaman → **daftar audio tetap** `app/assets/config/audio_catalog.json`
> (`tools/audio_catalog.py build` → juga `docs/daftar_audio_jam.csv`; `check SD_DIR` mencocokkan kartu SD): kata 0001–0063
> (urutan kelas model), huruf A–Z 0101–0126, frasa papan 0201+ (frasa = kata memakai file kata). Nomor tak pernah diubah, hanya
> ditambah. Ejaan diputar per huruf (kecuali ejaan = kata/frasa yang punya file). Papan hanya frasa dari daftar (sembunyikan /
> tambah kembali, tanpa ketik bebas); "Ubah ejaan" hanya A–Z. App: `services/watch_audio.dart` (`AudioCatalog`, `WatchAudio`
> = antarmuka BLE AUDIO_PLAY, diisi di M5; `RoutedSpeaker`). Isi MP3 kartu SD belum dibuat. `flutter test` 87 lulus.
> **Logo** (2026-12-15): sumber satu-satunya JPEG WhatsApp (`data/WhatsApp Image 2026-12-15 at 16.31.56.jpeg`, latar putih).
> `tools/make_app_icons.py` → latar putih dibuang (`app/assets/brand/signova_logo.png` lengkap, `signova_mark.png` simbol),
> ikon launcher (biasa + adaptif, latar putih), tanda splash. Logo di header perkenalan (lengkap) & Beranda (tanpa slogan, `signova_logo_noslogan.png`; disetujui user) (`SignovaLogo`); label app "Signova".
> **App ↔ jam kanan & kiri (BLE)** (2026-12-16, diminta user): `app/lib/watch/` = port `watch.py` (protokol, `PoseCalibration`
> dengan penyelarasan heading + pelacak drift, cermin kiri) + `GloveStream`; `WatchConnection` (HELLO/cek sisi/SET_TIME/
> STREAM_START, ACK, sambung ulang 3 s, kalibrasi dipertahankan bila putus < 1 menit), `GloveHub` (frame kanan + pose kiri segar
> < 0,25 s, seperti `GloveSource`; `BleWatchAudio` → DFPlayer), `flutter_blue_plus` **1.36.8** (BSD-3; 2.x berlisensi komersial).
> Kalibrasi pose otomatis 2 s setelah data mengalir, ulang dengan tahan B1 / tombol layar; B1 = YA, B2 = BUKAN, tahan B2 = jeda;
> OLED menampilkan kartu Confirm. Huruf: jam kanan saja → `one10`, dua jam → `two26`. Id jam disimpan & disambung ulang saat app
> dibuka. Kesetaraan Dart vs Python: `tools/export_watch_fixtures.py` → `app/test/fixtures/watch/` (selisih 5e-14). `flutter test`
> 105 lulus. **Belum dicoba dengan jam asli**; belum: layanan latar depan, rekam sesi. Rincian:
> `docs/spesifikasi_app.md` §7.0.
> **Model huruf fine-tune glove di app** (2026-12-16): `export_onnx` juga mengekspor `models/letters_glove/mlp_<set>_ft.pt` →
> `letters_<set>_glove.onnx` (+ `glove_sessions` di .json; `--letters-only`), `export_app_assets` membundelnya bila ada. App memakai
> model glove hanya saat sumber = jam (kanan saja → one10_glove, dua jam → two26_glove), selain itu/bila aset tak ada → model video.
> Kini terbundel: `letters_one10_glove` (sesi p01_20261215_235129; ORT vs torch 4,8e-7). two26 glove belum ada (belum ada rekaman
> huruf dua tangan). `flutter test` 107 lulus.
> **APK untuk dibagikan** (2026-12-16, keputusan user: kunci debug, tanpa klip replay): `tools/build_share_apk.sh` →
> `dist/signova-<versi>-arm64.apk` (±56 MB) & `-arm32.apk` (±46 MB); `assets/replay` dipindah sementara saat build. Pindah ke
> kunci rilis nanti = penerima harus uninstall dulu. Rilis belum diuji jalan di HP (HP terputus saat uji).

---

## Gaya kerja
- Kode & identifier dalam bahasa Inggris; penjelasan ke user dalam Bahasa Indonesia.
- Setiap fase: tulis test dulu untuk matematika rotasi, jalankan, laporkan hasil.
- Ringkas laporan di akhir sesi: apa yang selesai, hasil test, apa yang perlu dicek user.
