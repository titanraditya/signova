#!/usr/bin/env python3
"""
Signova - generator pemetaan kata/frasa -> nomor file audio DFPlayer.

Satu sumber kebenaran: vocabulary.csv  (kolom: id,text,filename,category,duration_ms)
  id          nomor file di microSD: /MP3/NNNN.mp3  (1..9999)  <- inilah yang dikirim aplikasi (PLAY_IDS)
  text        kata/frasa untuk PLAY_TEXT (dicocokkan di firmware). Boleh kosong = hanya bisa dipanggil lewat ID.
  filename    nama file sumber (untuk menyiapkan microSD)
  category    bebas (dokumentasi)
  duration_ms bebas (dokumentasi; dipakai untuk estimasi)

Pemakaian:
  python3 gen_vocab.py vocabulary.csv --header ../DeviceB/vocabulary.h
  python3 gen_vocab.py vocabulary.csv --sd-src ./rekaman --sd-out ./SDCARD      # menyalin & menomori file ke SDCARD/MP3/NNNN.mp3

Normalisasi teks HARUS sama dengan firmware (vocab.h): huruf ASCII -> huruf kecil, huruf/angka dipertahankan,
selain itu = pemisah kata. Teks non-ASCII tidak didukung pada kunci text (pakai ID).
"""
import argparse, csv, os, re, shutil, sys

MAX_WORDS_CAP = 8

def normalize(text: str) -> str:
    out, in_word = [], False
    for ch in text:
        c = ch.lower() if 'A' <= ch <= 'Z' else ch
        if ('a' <= c <= 'z') or ('0' <= c <= '9'):
            out.append(c); in_word = True
        else:
            if in_word: out.append(' ')
            in_word = False
    return ''.join(out).strip()

def load(path):
    rows, ids, texts, errors = [], {}, {}, []
    with open(path, newline='', encoding='utf-8') as f:
        rd = csv.DictReader(f)
        need = {'id', 'text', 'filename'}
        if not need.issubset(rd.fieldnames or []):
            sys.exit(f"CSV harus punya kolom: {sorted(need)} (+ category, duration_ms opsional)")
        for ln, r in enumerate(rd, start=2):
            try:
                i = int(r['id'])
            except ValueError:
                errors.append(f"baris {ln}: id bukan angka: {r['id']!r}"); continue
            if not (1 <= i <= 9999): errors.append(f"baris {ln}: id {i} di luar 1..9999")
            if i in ids: errors.append(f"baris {ln}: id {i} duplikat dengan baris {ids[i]}")
            ids[i] = ln
            raw = (r['text'] or '').strip()
            if raw and not raw.isascii(): errors.append(f"baris {ln}: text non-ASCII ({raw!r}); gunakan ID atau ejaan ASCII")
            norm = normalize(raw) if raw.isascii() else ''
            if raw and not norm: errors.append(f"baris {ln}: text {raw!r} kosong setelah normalisasi")
            if norm:
                if norm in texts: errors.append(f"baris {ln}: text {norm!r} duplikat dengan baris {texts[norm]}")
                texts[norm] = ln
                if len(norm.split()) > MAX_WORDS_CAP: errors.append(f"baris {ln}: frasa lebih dari {MAX_WORDS_CAP} kata")
            rows.append({'id': i, 'norm': norm, 'raw': raw, 'filename': (r['filename'] or '').strip(), 'line': ln})
    if errors:
        print("KESALAHAN pada CSV:", file=sys.stderr)
        for e in errors: print("  - " + e, file=sys.stderr)
        sys.exit(1)
    return rows

def write_header(rows, path):
    entries = sorted([r for r in rows if r['norm']], key=lambda r: r['norm'])   # urutan byte ASCII == strcmp di firmware
    max_words = max([len(r['norm'].split()) for r in entries] or [1])
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write("// FILE HASIL GENERATOR - JANGAN DIEDIT. Sumber: tools/vocabulary.csv (jalankan tools/gen_vocab.py)\n")
        f.write("#pragma once\n#include \"vocab.h\"\n\n")
        f.write(f"constexpr size_t VOCAB_COUNT = {len(entries)};\n")
        f.write(f"constexpr uint8_t VOCAB_MAX_WORDS = {max_words};\n")
        f.write("static const VocabEntry VOCAB[VOCAB_COUNT] = {\n")
        for r in entries:
            f.write(f"  {{\"{r['norm']}\", {r['id']}}},\n")
        f.write("};\n")
    print(f"{path}: {len(entries)} entri teks, frasa terpanjang {max_words} kata, {len(rows)} ID total")

def prepare_sd(rows, src, out):
    mp3 = os.path.join(out, 'MP3')
    os.makedirs(mp3, exist_ok=True)
    missing, copied = [], 0
    for r in sorted(rows, key=lambda r: r['id']):
        if not r['filename']: missing.append((r['id'], '(filename kosong)')); continue
        s = os.path.join(src, r['filename'])
        if not os.path.isfile(s): missing.append((r['id'], r['filename'])); continue
        shutil.copyfile(s, os.path.join(mp3, f"{r['id']:04d}.mp3")); copied += 1
    print(f"{mp3}: {copied} file disalin sebagai NNNN.mp3")
    if missing:
        print(f"PERINGATAN: {len(missing)} file sumber tidak ditemukan:", file=sys.stderr)
        for i, n in missing: print(f"  id {i:04d}: {n}", file=sys.stderr)
        return 1
    print("Salin isi folder ke ROOT kartu microSD (FAT32). Urutan penyalinan tidak berpengaruh: firmware memanggil berdasarkan nomor.")
    return 0

def main():
    ap = argparse.ArgumentParser(description="Generator vocabulary Signova")
    ap.add_argument('csv'); ap.add_argument('--header'); ap.add_argument('--sd-src'); ap.add_argument('--sd-out')
    a = ap.parse_args()
    rows = load(a.csv)
    if a.header: write_header(rows, a.header)
    rc = 0
    if a.sd_src or a.sd_out:
        if not (a.sd_src and a.sd_out): sys.exit("--sd-src dan --sd-out harus dipakai bersama")
        rc = prepare_sd(rows, a.sd_src, a.sd_out)
    if not (a.header or a.sd_src): print(f"CSV valid: {len(rows)} baris")
    sys.exit(rc)

if __name__ == '__main__':
    main()
