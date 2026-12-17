#include "display_manager.h"
#include "config.h"
#include "state_manager.h"
#include "text_wrap.h"
#include "i2c_bus.h"
#include "wall_clock.h"
#include <U8g2lib.h>
#include <Wire.h>
#include <math.h>
#include <esp_timer.h>

#if defined(OLED_CONTROLLER_SSD1306)
static U8G2_SSD1306_128X64_NONAME_F_HW_I2C u8g2(U8G2_R0, U8X8_PIN_NONE);
#else
static U8G2_SH1106_128X64_NONAME_F_HW_I2C u8g2(U8G2_R0, U8X8_PIN_NONE);
#endif

namespace display {

static bool s_present = false;
static uint8_t s_prev[1024];
static bool s_rowSynced[8] = {false, false, false, false, false, false, false, false};
static uint8_t s_contrast = 0;                       // 0 = belum diketahui -> dipaksa diatur pada render pertama

static const char* modeName(uint8_t m) {
  switch (m) { case SMODE_GESTURE: return "GESTURE"; case SMODE_VOICE: return "VOICE"; case SMODE_BOTH: return "GEST+VOICE"; default: return "JAM"; }
}
static const char* linkName(uint8_t l) {
  switch (l) { case LA_CONNECTED: return "CONN"; case LA_STREAMING: return "STRM"; case LA_LOST: return "LOST"; default: return "----"; }
}

bool begin() {
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  Wire.setClock(400000);
  Wire.beginTransmission(0x3C);
  s_present = (Wire.endTransmission() == 0);
  if (!s_present) {
    Serial.println("[OLED] WARN: tidak ada perangkat di 0x3C (kabel SDA/SCL/alamat?). Layar dinonaktifkan.");
    return false;
  }
  u8g2.begin();
  u8g2.setBusClock(400000);
  u8g2.clearBuffer();
  u8g2.setFont(u8g2_font_10x20_tf);
  u8g2.drawStr(14, 30, "SIGNOVA");
  u8g2.setFont(u8g2_font_6x10_tf);
  u8g2.drawStr(34, 50, "starting...");
  u8g2.sendBuffer();
  Serial.println("[OLED] siap");
  return true;
}

static void drawCenter(const char* s, int y, int ox = 0) {
  int w = u8g2.getStrWidth(s);
  u8g2.drawStr((128 - w) / 2 + ox, y, s);
}

// ====================================================================== mode lain (Gesture/Voice)
static void drawMain(const UiSnapshot& s, uint32_t now) {
  char buf[32];
  u8g2.setFont(u8g2_font_6x10_tf);
  u8g2.drawStr(0, 9, modeName(s.mode));
  bool rec = s.recGesture || s.recVoice;
  const char* ind = "STOP";
  if (rec && s.recGesture && s.aUsed && s.linkA == LA_LOST) ind = "LOST";
  else if (rec) ind = "REC";
  int iw = u8g2.getStrWidth(ind);
  u8g2.drawStr(128 - iw, 9, ind);
  if (rec && ind[0] == 'R' && ((now / 500) & 1)) u8g2.drawDisc(128 - iw - 6, 5, 3);

  snprintf(buf, sizeof(buf), "A:%s %02X B:%02X PH:%s", linkName(s.linkA), s.aMask, s.bMask, s.phone ? "ON" : "--");
  u8g2.drawStr(0, 20, buf);
  u8g2.drawHLine(0, 23, 128);

  static uint16_t textVer = 0xFFFF; static uint32_t textStart = 0;
  if (s.textVersion != textVer) { textVer = s.textVersion; textStart = now; }
  static char lines[16][26];
  int n = wrap_text(s.text, 25, &lines[0][0], 16);
  int off = 0;
  if (n > 3) {
    uint32_t el = now - textStart;
    if (el > 2000) off = (int)((el - 2000) / 1500);
    if (off > n - 3) off = n - 3;
  }
  u8g2.setFont(u8g2_font_5x7_tf);
  for (int i = 0; i < 3 && off + i < n; i++) u8g2.drawStr(0, 32 + 8 * i, lines[off + i]);

  static uint16_t errVer = 0; static uint32_t errStart = 0;
  if (s.errorVersion != errVer) { errVer = s.errorVersion; errStart = now; }
  if (s.error[0] && (uint32_t)(now - errStart) < ERROR_SHOW_MS) {
    u8g2.drawBox(0, 55, 128, 9);
    u8g2.setDrawColor(0);
    u8g2.drawStr(2, 62, s.error);
    u8g2.setDrawColor(1);
  } else {
    snprintf(buf, sizeof(buf), "MIC:%s SNS:%s V%u", s.micOn ? (s.micMuted ? "MUT" : "ON") : "OFF", s.sensorOn ? "ON" : "OFF", s.volume);
    u8g2.drawStr(0, 62, buf);
  }
}

static void drawDiag(const UiSnapshot& s) {
  char buf[32];
  u8g2.setFont(u8g2_font_5x7_tf);
  u8g2.drawStr(0, 8, "DIAGNOSTIK");
  snprintf(buf, sizeof(buf), "LOST A>B:%lu", (unsigned long)s.lostFrames);        u8g2.drawStr(0, 18, buf);
  snprintf(buf, sizeof(buf), "DROP B>HP:%lu", (unsigned long)s.droppedB);          u8g2.drawStr(0, 26, buf);
  snprintf(buf, sizeof(buf), "AUDIO OVR:%lu", (unsigned long)s.audioOverruns);     u8g2.drawStr(0, 34, buf);
  snprintf(buf, sizeof(buf), "MTU:%u RSSI A:%d", s.mtu, s.rssiA);                  u8g2.drawStr(0, 42, buf);
  snprintf(buf, sizeof(buf), "HEAP MIN:%luK", (unsigned long)s.heapMinKb);         u8g2.drawStr(0, 50, buf);
  snprintf(buf, sizeof(buf), "A:%s MASK:%02X Q:%u", linkName(s.linkA), s.aMask, s.playQueue); u8g2.drawStr(0, 58, buf);
}

static void drawLostOverlay() {
  u8g2.setFont(u8g2_font_10x20_tf);
  drawCenter("A LOST", 28);
  u8g2.setFont(u8g2_font_6x10_tf);
  drawCenter("Sensor putus", 42);
  drawCenter("B1 tutup  B2 ulang", 58);
}

static void drawPlayOverlay(const UiSnapshot& s) {
  char buf[32];
  u8g2.setFont(u8g2_font_10x20_tf);
  drawCenter("PLAYING", 26);
  u8g2.setFont(u8g2_font_6x10_tf);
  snprintf(buf, sizeof(buf), "id %u   sisa %u", s.playingId, s.playQueue);
  drawCenter(buf, 42);
  drawCenter("B2: STOP", 58);
}

// ====================================================================== JAM
// Geser konten 1 piksel per menit (pola 3x3) agar piksel yang sama tidak menyala terus (burn-in OLED).
static void pixelShift(const LocalTime* t, int& ox, int& oy) {
  if (!t) { ox = oy = 0; return; }
  ox = (int)(t->minute % 3) - 1;
  oy = (int)((t->minute / 3) % 3) - 1;
}

static void drawDash(int x, int y, int w, int h = 3) { u8g2.drawBox(x, y, w, h); }

static void drawBigTime(const LocalTime* t, int ox, int oy, uint32_t now) {
  u8g2.setFont(u8g2_font_logisoso28_tn);
  const int dw = u8g2.getStrWidth("0"), cw = 10;
  const int total = 4 * dw + cw + 8;
  int x = (128 - total) / 2 + ox;
  const int base = 36 + oy;
  int d[4] = {-1, -1, -1, -1};
  if (t) { d[0] = t->hour / 10; d[1] = t->hour % 10; d[2] = t->minute / 10; d[3] = t->minute % 10; }
  char c[2] = {0, 0};
  for (int i = 0; i < 4; i++) {
    if (i == 2) {                                                   // titik dua berkedip 1 Hz
      bool on = t ? (t->ms < 500) : (((now / 500) & 1) != 0);
      if (on) { u8g2.drawDisc(x + cw / 2, base - 20, 2); u8g2.drawDisc(x + cw / 2, base - 8, 2); }
      x += cw + 2;
    }
    if (d[i] >= 0) { c[0] = (char)('0' + d[i]); u8g2.drawStr(x, base, c); }
    else drawDash(x + dw / 5, base - 14, dw * 3 / 5);               // belum sinkron: "--:--"
    x += dw + 2;
  }
}

static void drawUnsyncedHint(int y1, int y2, int ox = 0) {
  u8g2.setFont(u8g2_font_6x10_tf);
  drawCenter("BELUM SINKRON", y1, ox);
  u8g2.setFont(u8g2_font_5x7_tf);
  drawCenter("Buka aplikasi Signova", y2, ox);
}

static void drawDigitalFace(const UiSnapshot& s, const LocalTime* t, uint32_t now) {
  int ox, oy; pixelShift(t, ox, oy);
  drawBigTime(t, ox, oy, now);
  if (t) {
    // Bilah detik halus (diperbarui ~10x/detik)
    uint32_t msInMin = (uint32_t)t->second * 1000u + t->ms;
    int fill = (int)((msInMin * 118u) / 60000u);
    u8g2.drawFrame(4 + ox, 41 + oy, 120, 4);
    if (fill > 0) u8g2.drawBox(5 + ox, 42 + oy, fill, 2);
    char buf[32];
    snprintf(buf, sizeof(buf), "%s, %u %s %d", weekday_name(t->weekday), t->day, month_short(t->month), t->year);
    u8g2.setFont(u8g2_font_6x10_tf);
    drawCenter(buf, 60 + oy, ox);
  } else {
    drawUnsyncedHint(56, 63);
  }
  if (s.phone) { u8g2.setFont(u8g2_font_5x7_tf); u8g2.drawStr(112, 7, "BT"); }   // ikon status ponsel
}

static void hand(int cx, int cy, float a, int len) {
  int x = cx + (int)lroundf((float)len * sinf(a));
  int y = cy - (int)lroundf((float)len * cosf(a));
  u8g2.drawLine(cx, cy, x, y);
}

static void drawAnalogFace(const UiSnapshot& s, const LocalTime* t, uint32_t now) {
  int ox, oy; pixelShift(t, ox, oy);
  const int cx = 32 + ox, cy = 32 + oy, r = 30;
  const float PI2 = 6.2831853f;
  u8g2.drawCircle(cx, cy, r);
  for (int i = 0; i < 12; i++) {                                   // tanda jam; 12/3/6/9 lebih panjang
    float a = (float)i * PI2 / 12.0f;
    int r1 = (i % 3 == 0) ? r - 6 : r - 3;
    u8g2.drawLine(cx + (int)lroundf((float)r1 * sinf(a)), cy - (int)lroundf((float)r1 * cosf(a)),
                  cx + (int)lroundf((float)(r - 1) * sinf(a)), cy - (int)lroundf((float)(r - 1) * cosf(a)));
  }
  char buf[16];
  if (t) {
    float sec = (float)t->second + (float)t->ms / 1000.0f;
    float min = (float)t->minute + sec / 60.0f;
    float hr = (float)(t->hour % 12) + min / 60.0f;
    float ah = hr * PI2 / 12.0f, am = min * PI2 / 60.0f, as = sec * PI2 / 60.0f;
    hand(cx, cy, ah, 14); hand(cx + 1, cy, ah, 14);                // jarum jam (tebal)
    hand(cx, cy, am, 22); hand(cx, cy + 1, am, 22);                // jarum menit (tebal)
    hand(cx, cy, as, 27);                                          // jarum detik menyapu halus
    u8g2.drawDisc(cx, cy, 2);
    snprintf(buf, sizeof(buf), "%02u:%02u", t->hour, t->minute);
    u8g2.setFont(u8g2_font_10x20_tf);
    u8g2.drawStr(72, 26, buf);
    u8g2.setFont(u8g2_font_6x10_tf);
    snprintf(buf, sizeof(buf), ":%02u", t->second);                u8g2.drawStr(72, 38, buf);
    snprintf(buf, sizeof(buf), "%s %u", weekday_short(t->weekday), t->day);              u8g2.drawStr(72, 51, buf);   // maks 6 karakter = 36 px
    snprintf(buf, sizeof(buf), "%s %d", month_short(t->month), t->year);                u8g2.drawStr(72, 62, buf);   // 8 karakter = 48 px -> berakhir x=120
  } else {
    u8g2.drawDisc(cx, cy, 2);
    u8g2.setFont(u8g2_font_10x20_tf);
    u8g2.drawStr(72, 26, "--:--");
    u8g2.setFont(u8g2_font_6x10_tf);
    u8g2.drawStr(72, 44, "BELUM");
    u8g2.drawStr(72, 56, "SINKRON");
  }
  (void)now; (void)s;
}

static void drawCalendarFace(const UiSnapshot& s, const LocalTime* t, uint32_t now) {
  (void)s;
  if (!t) {
    u8g2.setFont(u8g2_font_6x10_tf);
    drawCenter("KALENDER", 24);
    drawUnsyncedHint(42, 54);
    return;
  }
  int ox, oy; pixelShift(t, ox, oy);
  char buf[16];
  u8g2.setFont(u8g2_font_5x7_tf);
  snprintf(buf, sizeof(buf), "%s %d", month_short(t->month), t->year);
  u8g2.drawStr(2 + ox, 7 + oy, buf);
  static const char hdr[7] = {'M', 'S', 'S', 'R', 'K', 'J', 'S'};   // Min Sen Sel Rab Kam Jum Sab
  for (int c = 0; c < 7; c++) { char h[2] = {hdr[c], 0}; u8g2.drawStr(2 + c * 12 + 6 + ox, 16 + oy, h); }
  const uint8_t first = first_weekday_of_month(t->year, t->month), dim = days_in_month(t->year, t->month);
  for (int day = 1; day <= dim; day++) {
    int idx = first + day - 1, col = idx % 7, row = idx / 7;
    int x = 2 + col * 12 + ox, y = 23 + row * 7 + oy;
    snprintf(buf, sizeof(buf), "%d", day);
    int len = day < 10 ? 1 : 2, tx = x + 12 - 5 * len - 1;
    if (day == t->day) {                                           // hari ini: kotak terbalik
      u8g2.drawBox(x, y - 6, 11, 7);
      u8g2.setDrawColor(0); u8g2.drawStr(tx, y, buf); u8g2.setDrawColor(1);
    } else u8g2.drawStr(tx, y, buf);
  }
  u8g2.drawVLine(88 + ox, 0, 64);
  u8g2.setFont(u8g2_font_6x10_tf);
  snprintf(buf, sizeof(buf), "%02u:%02u", t->hour, t->minute);
  u8g2.drawStr(91 + ox, 10 + oy, buf);
  if (t->ms < 500) u8g2.drawPixel(121 + ox, 4 + oy);               // penanda detik kecil
  snprintf(buf, sizeof(buf), "%u", t->day);
  u8g2.setFont(u8g2_font_10x20_tf);
  u8g2.drawStr(91 + (t->day < 10 ? 10 : 0) + ox, 38 + oy, buf);
  u8g2.setFont(u8g2_font_6x10_tf);
  u8g2.drawStr(91 + ox, 52 + oy, weekday_short(t->weekday));
  u8g2.drawStr(91 + ox, 62 + oy, month_short(t->month));
  (void)now;
}

static void ageText(uint64_t ageSec, char* out, size_t n) {
  if (ageSec < 60) snprintf(out, n, "%us lalu", (unsigned)ageSec);
  else if (ageSec < 3600) snprintf(out, n, "%um lalu", (unsigned)(ageSec / 60));
  else snprintf(out, n, "%uj lalu", (unsigned)(ageSec / 3600));
}

// Panel info singkat (B2 pendek pada jam): status koneksi dan umur sinkronisasi.
static void drawPeek(const UiSnapshot& s, uint64_t nowUs) {
  char buf[28];
  u8g2.setDrawColor(0); u8g2.drawBox(6, 10, 116, 46);
  u8g2.setDrawColor(1); u8g2.drawFrame(6, 10, 116, 46);
  u8g2.setFont(u8g2_font_6x10_tf);
  snprintf(buf, sizeof(buf), "HP:%s A:%s B:%02X", s.phone ? "ON" : "--", linkName(s.linkA), s.bMask);
  u8g2.drawStr(11, 23, buf);
  if (s.clock.valid) { char a[16]; ageText((nowUs - s.clock.lastSyncUs) / 1000000ull, a, sizeof(a)); snprintf(buf, sizeof(buf), "Sinkron: %s", a); }
  else snprintf(buf, sizeof(buf), "Belum sinkron");
  u8g2.drawStr(11, 35, buf);
  uint32_t u = s.uptimeS;
  snprintf(buf, sizeof(buf), "Aktif %02lu:%02lu:%02lu", (unsigned long)(u / 3600), (unsigned long)((u / 60) % 60), (unsigned long)(u % 60));
  u8g2.drawStr(11, 47, buf);
}

// Teks dari aplikasi (mis. hasil STT) muncul sebentar sebagai banner di bawah layar jam.
static void drawBanner(const UiSnapshot& s) {
  static char lines[2][25];                           // 24 kolom (+1 terminator): stride harus = kolom + 1
  int n = wrap_text(s.text, 24, &lines[0][0], 2);
  u8g2.setDrawColor(0); u8g2.drawBox(0, 41, 128, 23);
  u8g2.setDrawColor(1); u8g2.drawFrame(0, 41, 128, 23);
  u8g2.setFont(u8g2_font_5x7_tf);
  for (int i = 0; i < n && i < 2; i++) u8g2.drawStr(3, 41 + 9 + 8 * i, lines[i]);
}

static void drawClock(const UiSnapshot& s, uint32_t now) {
  const uint64_t nowUs = (uint64_t)esp_timer_get_time();
  LocalTime t;
  const LocalTime* tp = nullptr;
  if (s.clock.valid) { t = wall_local(s.clock, nowUs); tp = &t; }

  if (s.page == 1) drawAnalogFace(s, tp, now);
  else if (s.page == 2) drawCalendarFace(s, tp, now);
  else drawDigitalFace(s, tp, now);

  static uint16_t bannerVer = 0xFFFF; static uint32_t bannerStart = 0;
  if (s.textVersion != bannerVer) { bannerVer = s.textVersion; bannerStart = now; }
  if (s.text[0] && (uint32_t)(now - bannerStart) < CLOCK_BANNER_MS) drawBanner(s);
  if (s.peek) drawPeek(s, nowUs);
}

// ====================================================================== umum
// Redup saat jam tidak disentuh (hemat dan mengurangi burn-in); sentuhan tombol/perintah/event membangunkan.
static void updateContrast(const UiSnapshot& s, uint32_t now) {
  static uint16_t lastAct = 0xFFFF; static uint32_t lastActMs = 0;
  if (s.activity != lastAct) { lastAct = s.activity; lastActMs = now; }
  bool wantDim = s.mode == SMODE_IDLE && !s.peek && !s.playing && (uint32_t)(now - lastActMs) > CLOCK_DIM_AFTER_MS;
  uint8_t target = wantDim ? CLOCK_DIM_CONTRAST : CLOCK_FULL_CONTRAST;
  if (target == s_contrast) return;
  if (!i2cbus::lock(30)) return;
  u8g2.setContrast(target);
  i2cbus::unlock();
  s_contrast = target;
}

void render(const UiSnapshot& s, uint32_t now) {
  if (!s_present) return;
  updateContrast(s, now);
  u8g2.clearBuffer();
  u8g2.setDrawColor(1);
  if (s.playing) drawPlayOverlay(s);                  // prioritas tertinggi
  else if (s.lostOverlay) drawLostOverlay();
  else if (s.mode == SMODE_IDLE) { if (s.page == 3) drawDiag(s); else drawClock(s, now); }
  else if (s.page == 1) drawDiag(s);
  else drawMain(s, now);

  // Kirim ke layar HANYA baris ubin (128 byte, ±3 ms) yang berubah, masing-masing di dalam lock bus I2C.
  // Dengan begitu sampling sensor lokal (100 Hz) paling lama menunggu ±3 ms, bukan ±25 ms untuk satu layar penuh.
  const uint8_t* buf = u8g2.getBufferPtr();
  const int tw = u8g2.getBufferTileWidth(), rows = u8g2.getBufferTileHeight(), rowBytes = 8 * tw;
  if (rows > 8 || rowBytes * rows > (int)sizeof(s_prev)) return;
  for (int r = 0; r < rows; r++) {
    if (s_rowSynced[r] && memcmp(buf + r * rowBytes, s_prev + r * rowBytes, rowBytes) == 0) continue;
    if (!i2cbus::lock(30)) continue;                  // bus sibuk: coba lagi di frame berikutnya (baris tetap dianggap belum sinkron)
    u8g2.updateDisplayArea(0, r, tw, 1);
    i2cbus::unlock();
    memcpy(s_prev + r * rowBytes, buf + r * rowBytes, rowBytes);
    s_rowSynced[r] = true;
  }
}

}  // namespace display
