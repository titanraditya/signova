#include "display.h"
#include "config.h"
#if HAS_OLED
#include <U8g2lib.h>
#include "i2c_bus.h"

namespace display {

#if OLED_CONTROLLER_SH1106
static U8G2_SH1106_128X64_NONAME_F_HW_I2C s_u8g2(U8G2_R0, U8X8_PIN_NONE);
#else
static U8G2_SSD1306_128X64_NONAME_F_HW_I2C s_u8g2(U8G2_R0, U8X8_PIN_NONE);
#endif

static bool s_ok = false;
static uint8_t s_sent[1024];
static uint8_t s_dirty = 0xFF;           // bit r = tile row r must be pushed
static uint32_t s_lastRenderMs = 0;
static char s_text[proto::MAX_TEXT + 1] = "";
static bool s_prompt = false;
static uint32_t s_textMs = 0;
static char s_msg[24] = "";
static uint32_t s_msgUntil = 0;

void begin() {
  if (!bus::lock(1000)) return;
  s_ok = bus::probe(OLED_ADDR);
  if (s_ok) {
    s_u8g2.setI2CAddress(OLED_ADDR << 1);
    s_u8g2.setBusClock(I2C_CLOCK_HZ);
    s_u8g2.begin();   // Wire is already running on the same pins
    s_u8g2.clearBuffer();
    s_u8g2.sendBuffer();
    memset(s_sent, 0, sizeof(s_sent));
  }
  bus::unlock();
  Serial.printf("[OLED] %s\n", s_ok ? "siap" : "TIDAK ditemukan di 0x3C");
}

// UTF-8 -> ASCII (anything else becomes '?')
void setText(const uint8_t* t, uint8_t len, bool prompt) {
  uint8_t o = 0;
  for (uint8_t i = 0; i < len && o < proto::MAX_TEXT; i++) {
    uint8_t c = t[i];
    if (c < 0x80) s_text[o++] = (c >= 0x20) ? (char)c : ' ';
    else if ((c & 0xC0) == 0xC0) s_text[o++] = '?';   // start of a multi-byte character
  }
  s_text[o] = 0;
  s_prompt = prompt && o > 0;
  s_textMs = millis();
}

void showButton(uint8_t btn, uint8_t kind) {
  snprintf(s_msg, sizeof(s_msg), "B%u %s", btn, kind == 2 ? "tahan" : "tekan");
  s_msgUntil = millis() + 800;
}

void showMessage(const char* ascii, uint32_t ms) {
  strncpy(s_msg, ascii, sizeof(s_msg) - 1);
  s_msg[sizeof(s_msg) - 1] = 0;
  s_msgUntil = millis() + ms;
}

// Word wrap into at most maxLines lines of maxChars.
static uint8_t wrap(const char* s, char lines[][22], uint8_t maxLines, uint8_t maxChars) {
  uint8_t n = 0;
  while (*s && n < maxLines) {
    while (*s == ' ') s++;
    uint8_t len = strlen(s), take = len;
    if (len > maxChars) {
      take = maxChars;
      while (take > 0 && s[take] != ' ') take--;
      if (take == 0) take = maxChars;
    }
    memcpy(lines[n], s, take);
    lines[n][take] = 0;
    n++;
    s += take;
  }
  return n;
}

static void render(uint32_t now, const UiState& st) {
  s_u8g2.clearBuffer();
  // status bar
  s_u8g2.setFont(u8g2_font_5x7_tf);
  char bar[32];
  uint8_t ok = 0;
  for (uint8_t i = 0; i < proto::N_SENSORS; i++) ok += (st.okMask >> i) & 1;
  snprintf(bar, sizeof(bar), "%s %u/6 %s%s", st.connected ? (st.streaming ? "HP>>" : "HP") : "--",
           ok, st.biasOk ? "" : "G? ", st.playing ? "AUDIO" : "");
  s_u8g2.drawStr(0, 7, bar);
  if (st.timeSet) {
    char tm[12];
    snprintf(tm, sizeof(tm), "%02lu:%02lu", (unsigned long)(st.localSecondsOfDay / 3600),
             (unsigned long)(st.localSecondsOfDay / 60 % 60));
    s_u8g2.drawStr(128 - 25, 7, tm);
  }
  s_u8g2.drawHLine(0, 9, 128);

  bool textOn = s_text[0] && (OLED_TEXT_TIMEOUT_MS == 0 || now - s_textMs < OLED_TEXT_TIMEOUT_MS);
  if (textOn) {
    char lines[3][22];
    s_u8g2.setFont(u8g2_font_7x13_tf);
    uint8_t n = wrap(s_text, lines, 3, 18);
    for (uint8_t i = 0; i < n; i++) s_u8g2.drawStr(0, 23 + i * 13, lines[i]);
  } else if (st.timeSet) {
    char big[12];
    snprintf(big, sizeof(big), "%02lu:%02lu", (unsigned long)(st.localSecondsOfDay / 3600),
             (unsigned long)(st.localSecondsOfDay / 60 % 60));
    s_u8g2.setFont(u8g2_font_logisoso24_tn);
    s_u8g2.drawStr((128 - s_u8g2.getStrWidth(big)) / 2, 44, big);
  } else {
    s_u8g2.setFont(u8g2_font_7x13_tf);
    s_u8g2.drawStr(22, 32, "Signova R");
    s_u8g2.setFont(u8g2_font_5x7_tf);
    s_u8g2.drawStr(10, 46, st.connected ? "tersambung ke HP" : "buka aplikasi Signova");
  }

  // bottom line: message > calibration hint > YA/BUKAN prompt
  s_u8g2.setFont(u8g2_font_6x10_tf);
  if (now < s_msgUntil) s_u8g2.drawStr(0, 63, s_msg);
  else if (st.calibrating) s_u8g2.drawStr(0, 63, "Diamkan tangan...");
  else if (s_prompt && textOn) s_u8g2.drawStr(0, 63, "B1: YA   B2: BUKAN");
}

void service(uint32_t now, const UiState& st) {
  if (!s_ok) return;
  if (now - s_lastRenderMs >= 100 && s_dirty == 0) {
    s_lastRenderMs = now;
    render(now, st);
    const uint8_t* buf = s_u8g2.getBufferPtr();
    for (uint8_t r = 0; r < 8; r++)
      if (memcmp(buf + r * 128, s_sent + r * 128, 128) != 0) s_dirty |= 1u << r;
  }
  if (!s_dirty) return;
  // push one changed row per call, only if the bus is free right now
  uint8_t r = 0;
  while (!(s_dirty & (1u << r))) r++;
  if (!bus::lock(0)) return;
  s_u8g2.updateDisplayArea(0, r, 16, 1);
  bus::unlock();
  memcpy(s_sent + r * 128, s_u8g2.getBufferPtr() + r * 128, 128);
  s_dirty &= ~(1u << r);
}

}  // namespace display

#else   // left watch: no display
namespace display {
void begin() {}
void setText(const uint8_t*, uint8_t, bool) {}
void showButton(uint8_t, uint8_t) {}
void showMessage(const char*, uint32_t) {}
void service(uint32_t, const UiState&) {}
}  // namespace display
#endif
