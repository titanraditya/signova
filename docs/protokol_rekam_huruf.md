# Protokol Rekam Video Huruf BISINDO (10 huruf satu tangan)

Tujuan: mengumpulkan video beberapa orang yang memperagakan huruf BISINDO, untuk melatih
model pengenal huruf (sebelum glove jadi). Video diolah otomatis, jadi **ikuti format di bawah
dengan rapi**: itu yang paling menentukan kualitas data.

**Huruf:** C, E, I, J, L, O, R, U, V, Z (semua dengan **tangan kanan** saja).
Acuan bentuk: `reports/capsi_letters/acuan_huruf_satu_tangan.jpg` dan video aslinya di
`data/raw/capsi/videos/<HURUF>.mp4`. J dan Z bergerak: tiru gerakannya dari video.

---

## 1. Peserta
- Sebanyak mungkin orang berbeda; **minimal 5**, idealnya 8–10. Variasi orang lebih penting
  daripada jumlah ulangan.
- Utamakan pengguna BISINDO (Tuli/fasih); pembelajar boleh, setelah latihan dengan acuan.
- Minta **persetujuan** tiap peserta bahwa wajah & tangannya direkam untuk riset ini dan
  videonya tidak disebarkan.
- Peserta kidal tetap pakai tangan kanan bila nyaman; jika tidak, pakai tangan kiri dan catat
  (nanti dicerminkan).

## 2. Kamera & tempat
- HP **mendatar (landscape)**, diam di tripod/penyangga (jangan dipegang).
- **Kamera belakang** lebih aman. Kamera depan di sebagian HP menyimpan video terbalik
  (mirror); bila terpaksa pakai kamera depan, matikan "mirror front camera" di pengaturan.
- Resolusi 1080p, **30 fps** (60 fps lebih baik bila ada).
- Jarak ±1–1,5 m, kamera setinggi dada. Dalam gambar: **kepala sampai pinggang**, tangan
  tidak boleh keluar bingkai saat membentuk huruf.
- Cahaya terang dan merata dari depan; **jangan membelakangi jendela/lampu**.
- Latar polos bila bisa. Baju polos gelap, lengan pendek/digulung; lepas cincin/jam bila mungkin.

## 3. Cara merekam (satu video = satu huruf)
1. Mulai rekam. Tangan **turun di samping badan** ±2 detik.
2. Angkat tangan kanan ke depan dada, **bentuk huruf, tahan ±1 detik** (J/Z: lakukan gerakannya).
3. Turunkan tangan ke samping badan, diam ±1 detik.
4. Ulangi langkah 2–3 sampai **10 kali**.
5. Akhiri dengan tangan turun ±2 detik, stop rekam.

Variasikan sedikit secara alami antar ulangan (posisi tangan sedikit lebih tinggi/rendah,
miring sedikit), seperti orang berisyarat biasa. Bentuk jari tetap harus benar.

Tambahan per orang:
- **`idle`**: 30 detik gerakan tangan bebas yang **bukan** huruf (menggaruk, menunjuk,
  melambai, memegang dagu, dll). Ini contoh "bukan huruf" untuk model.
- **`kalibrasi`**: 3 detik tangan kanan datar di depan dada, telapak menghadap bawah, jari
  lurus ke depan (pose yang sama dengan kalibrasi glove nanti).

Per orang: 10 video huruf + 1 idle + 1 kalibrasi = 12 video, ±10 menit.

## 4. Nama file & penyimpanan
```
data/raw/letters_video/
├── peserta.csv
├── p01_C.mp4  p01_E.mp4  ...  p01_Z.mp4
├── p01_idle.mp4
├── p01_kalibrasi.mp4
├── p02_C.mp4  ...
```
- `pNN` = nomor peserta (p01, p02, ...). **Jangan pakai nama asli** di nama file.
- Huruf kapital. Bila satu huruf perlu diulang rekam, timpa file lamanya.
- `peserta.csv` (satu baris per orang, tanpa nama):
  ```
  id,tangan,kefasihan,hp,catatan
  p01,kanan,tuli,Samsung A54,
  p02,kanan,pembelajar,iPhone 12,kamera depan
  ```
  `tangan` = kanan/kiri (yang dipakai merekam); `kefasihan` = tuli / fasih / pembelajar.

## 5. Sebelum merekam semua orang
Rekam dulu **satu orang, 2 huruf (mis. `p01_V` dan `p01_J`)** lalu serahkan untuk dicek.
Dari situ pemotongan otomatis disetel dan kesalahan setelan kamera ketahuan lebih awal.
