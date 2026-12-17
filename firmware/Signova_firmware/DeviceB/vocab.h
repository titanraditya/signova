#pragma once
// Pencocokan teks -> daftar ID audio (greedy longest-match). Logika murni (diuji di PC).
// Normalisasi: huruf ASCII jadi huruf kecil, huruf/angka dipertahankan, selain itu = pemisah kata.
// Harus identik dengan tools/gen_vocab.py.
#include <stdint.h>
#include <stddef.h>
#include <string.h>

struct VocabEntry { const char* text; uint16_t id; };   // tabel WAJIB terurut strcmp menurut text

struct VocabResult { uint8_t count; uint8_t unknown; bool truncated; };

inline const VocabEntry* vocab_find(const VocabEntry* tab, size_t n, const char* key) {
  size_t lo = 0, hi = n;
  while (lo < hi) {
    size_t mid = (lo + hi) / 2;
    int c = strcmp(tab[mid].text, key);
    if (c == 0) return &tab[mid];
    if (c < 0) lo = mid + 1; else hi = mid;
  }
  return nullptr;
}

inline VocabResult vocab_text_to_ids(const VocabEntry* tab, size_t tabN, uint8_t maxWords,
                                     const char* utf8, size_t len, uint16_t* outIds, uint8_t maxIds) {
  VocabResult r = {0, 0, false};
  char norm[256];
  uint8_t ws[64], we[64];            // awal/akhir (eksklusif) tiap kata pada norm
  size_t o = 0; uint8_t nw = 0; bool inWord = false;
  for (size_t i = 0; i < len && o + 2 < sizeof(norm) && nw < 63; i++) {
    char c = utf8[i];
    if (c >= 'A' && c <= 'Z') c = (char)(c - 'A' + 'a');
    bool alnum = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');
    if (alnum) {
      if (!inWord) { ws[nw] = (uint8_t)o; inWord = true; }
      norm[o++] = c;
    } else if (inWord) {
      we[nw++] = (uint8_t)o; norm[o++] = ' '; inWord = false;
    }
  }
  if (inWord && nw < 64) { we[nw++] = (uint8_t)o; }
  norm[o] = 0;

  char phrase[128];
  uint8_t w = 0;
  while (w < nw) {
    uint8_t found = 0; const VocabEntry* hit = nullptr;
    uint8_t maxN = (uint8_t)((nw - w) < maxWords ? (nw - w) : maxWords);
    for (uint8_t k = maxN; k >= 1; k--) {
      size_t a = ws[w], b = we[w + k - 1];
      size_t l = b - a;
      if (l >= sizeof(phrase)) continue;
      memcpy(phrase, norm + a, l); phrase[l] = 0;
      hit = vocab_find(tab, tabN, phrase);
      if (hit) { found = k; break; }
    }
    if (hit) {
      if (r.count < maxIds) outIds[r.count++] = hit->id; else r.truncated = true;
      w = (uint8_t)(w + found);
    } else {
      if (r.unknown < 255) r.unknown++;
      w++;
    }
  }
  return r;
}
