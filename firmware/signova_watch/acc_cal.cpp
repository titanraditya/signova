#include "acc_cal.h"
#include <Preferences.h>

namespace acccal {

static Cal s_cal[8];
static uint8_t s_mask = 0;
static portMUX_TYPE s_mux = portMUX_INITIALIZER_UNLOCKED;
static const char* NS = "signova";

static void key(uint8_t ch, char out[8]) { snprintf(out, 8, "acc%u", ch); }

void begin() {
  Preferences p;
  if (!p.begin(NS, true)) return;   // namespace does not exist yet: nothing stored
  for (uint8_t ch = 0; ch < 8; ch++) {
    char k[8];
    key(ch, k);
    Cal c;
    if (p.getBytesLength(k) == sizeof(Cal) && p.getBytes(k, &c, sizeof(c)) == sizeof(c) && plausible(c)) {
      s_cal[ch] = c;
      s_mask |= 1u << ch;
    }
  }
  p.end();
}

bool get(uint8_t ch, Cal& out) {
  if (ch >= 8) return false;
  portENTER_CRITICAL(&s_mux);
  bool ok = s_mask >> ch & 1;
  if (ok) out = s_cal[ch];
  portEXIT_CRITICAL(&s_mux);
  return ok;
}

bool set(uint8_t ch, const Cal& c) {
  if (ch >= 8 || !plausible(c)) return false;
  Preferences p;
  if (!p.begin(NS, false)) return false;
  char k[8];
  key(ch, k);
  bool ok = p.putBytes(k, &c, sizeof(c)) == sizeof(c);
  p.end();
  if (!ok) return false;
  portENTER_CRITICAL(&s_mux);
  s_cal[ch] = c;
  s_mask |= 1u << ch;
  portEXIT_CRITICAL(&s_mux);
  return true;
}

bool clear(uint8_t ch) {
  if (ch >= 8) return false;
  Preferences p;
  if (p.begin(NS, false)) {
    char k[8];
    key(ch, k);
    p.remove(k);
    p.end();
  }
  portENTER_CRITICAL(&s_mux);
  s_mask &= ~(1u << ch);
  portEXIT_CRITICAL(&s_mux);
  return true;
}

uint8_t mask() { return s_mask; }

}  // namespace acccal
