#pragma once
// Word-wrap teks ASCII untuk OLED. Karakter non-ASCII/kontrol diganti spasi atau '?'. Logika murni.
#include <stdint.h>
#include <string.h>

// Salin sumber ke dst sebagai ASCII tercetak (maks cap-1 karakter). Byte non-ASCII (UTF-8) -> satu '?' per urutan.
inline size_t sanitize_ascii(const char* src, size_t n, char* dst, size_t cap) {
  size_t o = 0;
  for (size_t i = 0; i < n && o + 1 < cap; i++) {
    uint8_t c = (uint8_t)src[i];
    if (c >= 0x20 && c < 0x7F) dst[o++] = (char)c;
    else if (c == '\n' || c == '\r' || c == '\t') dst[o++] = ' ';
    else if (c >= 0xC0) dst[o++] = '?';          // awal urutan UTF-8; byte lanjutan (0x80..0xBF) dilewati
  }
  dst[o] = 0;
  return o;
}

// out: maxLines baris @ (cols+1) byte. Return jumlah baris terisi.
inline int wrap_text(const char* text, int cols, char* out, int maxLines) {
  int line = 0, col = 0;
  size_t n = strlen(text), i = 0;
  auto lineStart = [&](int l) { return out + (size_t)l * (cols + 1); };
  if (maxLines <= 0) return 0;
  lineStart(0)[0] = 0;
  while (i < n && line < maxLines) {
    while (i < n && text[i] == ' ') i++;                 // lewati spasi di awal kata
    if (i >= n) break;
    size_t j = i;
    while (j < n && text[j] != ' ') j++;
    int wl = (int)(j - i);
    while (wl > 0) {
      int need = wl + (col > 0 ? 1 : 0);
      if (col + need <= cols) {                          // muat di baris ini
        char* p = lineStart(line);
        if (col > 0) p[col++] = ' ';
        memcpy(p + col, text + i, wl); col += wl; p[col] = 0;
        i += wl; wl = 0;
      } else if (col > 0) {                              // pindah baris
        if (++line >= maxLines) return maxLines;
        col = 0; lineStart(line)[0] = 0;
      } else {                                           // kata lebih panjang dari baris: potong
        char* p = lineStart(line);
        memcpy(p, text + i, cols); p[cols] = 0;
        i += cols; wl -= cols;
        if (++line >= maxLines) return maxLines;
        col = 0; lineStart(line)[0] = 0;
      }
    }
  }
  return col > 0 ? line + 1 : line;
}
