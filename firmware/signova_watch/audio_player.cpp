#include "audio_player.h"
#include "config.h"
#if HAS_DFPLAYER
#include "dfplayer_frame.h"

namespace audio {

const char* reasonText(uint8_t r) {
  switch (r) {
    case 1: return "DFPlayer sibuk";
    case 2: case 9: return "DFPlayer tidur";
    case 3: return "galat serial";
    case 4: return "galat checksum";
    case 5: return "trek di luar file";
    case 6: return "file tidak ada";
    case 7: return "galat sisip";
    case 8: return "kartu SD gagal";
    case proto::AUDR_NO_ANSWER: return "DFPlayer diam";
    case proto::AUDR_NOT_STARTED: return "tidak mulai";
    case proto::AUDR_TIMEOUT: return "batas waktu";
    default: return "";
  }
}

enum class St : uint8_t { IDLE, STARTING, PLAYING };
static St s_st = St::IDLE;
static uint16_t s_queue[proto::MAX_PLAY_IDS];
static uint8_t s_qHead = 0, s_qLen = 0;
static uint16_t s_cur = 0;
static uint32_t s_stMs = 0, s_busyHighMs = 0;
static uint8_t s_volume = DFP_DEFAULT_VOLUME;
static dfp::Parser s_parser;
static bool s_finishedFlag = false;
static uint32_t s_playSentMs = 0;   // when the last PLAY command went out (duplicate "finished" filter)

struct Ev { uint8_t state; uint16_t id; uint8_t reason; };
static Ev s_ev[8];
static uint8_t s_evHead = 0, s_evLen = 0;

static void pushEv(uint8_t st, uint16_t id, uint8_t reason = 0) {
  if (s_evLen == 8) { s_evHead = (s_evHead + 1) % 8; s_evLen--; }
  s_ev[(s_evHead + s_evLen) % 8] = Ev{st, id, reason};
  s_evLen++;
}

static void send(uint8_t cmd, uint16_t param) {
  uint8_t f[10];
  dfp::build(f, cmd, param);
  Serial1.write(f, 10);
}

static bool busy() { return PIN_DFP_BUSY >= 0 && digitalRead(PIN_DFP_BUSY) == LOW; }

// The module needs ~1-2 s after power-up before it accepts commands: volume + card query are sent from
// service() once DFP_READY_MS has passed (re-sent until the module answers).
// If it never answers, TX/RX are swapped every two attempts (a crossed D6/D7 pair is a common wiring slip).
static uint32_t s_readyAt = 0;
static bool s_answered = false, s_swapped = false;
static bool s_busySeen = false;      // BUSY has gone LOW at least once (pin is wired)
static bool s_busyUnwired = false;   // module answers but BUSY never moves: rely on the "finished" message
static uint16_t s_files = 0;
static uint8_t s_queries = 0;
static constexpr uint32_t DFP_READY_MS = 2000;
static constexpr uint8_t DFP_MAX_QUERIES = 8;

static void openUart() {
  int rx = s_swapped ? PIN_DFP_TX : PIN_DFP_RX, tx = s_swapped ? PIN_DFP_RX : PIN_DFP_TX;
  Serial1.end();
  Serial1.begin(9600, SERIAL_8N1, rx, tx);
}

void begin() {
  openUart();
  if (PIN_DFP_BUSY >= 0) pinMode(PIN_DFP_BUSY, INPUT_PULLUP);
  s_readyAt = millis() + DFP_READY_MS;
}

uint8_t play(const uint16_t* ids, uint8_t n, bool append) {
  if (n == 0 || n > proto::MAX_PLAY_IDS) return proto::ACK_BAD_PARAM;
  for (uint8_t i = 0; i < n; i++) if (ids[i] == 0 || ids[i] > 9999) return proto::ACK_BAD_PARAM;
  if (!append) {
    if (s_st != St::IDLE) { send(dfp::CMD_STOP, 0); pushEv(proto::AUD_STOPPED, s_cur); }
    s_st = St::IDLE;
    s_qLen = 0;
  }
  if (s_qLen + n > proto::MAX_PLAY_IDS) return proto::ACK_QUEUE_FULL;
  for (uint8_t i = 0; i < n; i++) s_queue[(s_qHead + s_qLen++) % proto::MAX_PLAY_IDS] = ids[i];
  return proto::ACK_OK;
}

void stop() {
  if (s_st != St::IDLE) { send(dfp::CMD_STOP, 0); pushEv(proto::AUD_STOPPED, s_cur); }
  s_st = St::IDLE;
  s_qLen = 0;
}

void setVolume(uint8_t v) {
  s_volume = v > 30 ? 30 : v;
  send(dfp::CMD_VOLUME, s_volume);
}
uint8_t volume() { return s_volume; }
bool playing() { return s_st != St::IDLE; }
uint8_t readyState(uint16_t& files) {
  files = s_files;
  return s_answered ? 1 : (s_queries >= DFP_MAX_QUERIES ? 2 : 0);
}

void service(uint32_t now) {
  if (!s_answered && s_queries < DFP_MAX_QUERIES && (int32_t)(now - s_readyAt) >= 0) {
    if (s_queries > 0 && s_queries % 2 == 0) { s_swapped = !s_swapped; openUart(); }
    send(dfp::CMD_VOLUME, s_volume);
    send(dfp::CMD_QUERY_TF_FILES, 0);
    s_queries++;
    s_readyAt = now + 700;
    if (s_queries == DFP_MAX_QUERIES)
      Serial.println("[DFP] DFPlayer TIDAK menjawab di kedua arah TX/RX (cek daya VCC/GND, kartu SD, modul)");
  }
  while (Serial1.available()) {
    if (s_parser.feed((uint8_t)Serial1.read())) {
      if (s_parser.cmd == dfp::EV_TF_FINISHED) {
        // The module often repeats "finished" a few ms later. When the next track was started right after
        // the first message, the repeat would end that track at once (spelled letters cut short): ignore
        // "finished" that comes too soon after a PLAY. Our shortest file (a letter) is ~0.4 s long.
        if (s_st == St::IDLE || millis() - s_playSentMs >= DFP_FINISH_IGNORE_MS) s_finishedFlag = true;
      }
      else if (s_parser.cmd == dfp::CMD_QUERY_TF_FILES) {
        if (!s_answered) s_files = s_parser.param;
        if (!s_answered)
          Serial.printf("[DFP] siap: kartu SD berisi %u file, volume %u%s\n", s_parser.param, s_volume,
                        s_swapped ? "  -- CATATAN: kabel TX/RX DFPlayer tertukar (D6<->D7), firmware menyesuaikan" : "");
        s_answered = true;
      } else if (s_parser.cmd == dfp::EV_CARD_ONLINE) {
        Serial.printf("[DFP] modul menyala (status 0x%02X)\n", s_parser.param);
      } else if (s_parser.cmd == dfp::EV_ERROR) {
        static const char* err[] = {"?", "sibuk", "tidur", "galat serial", "checksum", "nomor trek di luar file",
                                    "file tidak ditemukan", "galat sisip", "kartu SD gagal", "masuk tidur"};
        Serial.printf("[DFP] GALAT %u: %s\n", s_parser.param, s_parser.param < 10 ? err[s_parser.param] : "?");
        if (s_st != St::IDLE) { pushEv(proto::AUD_ERROR, s_cur, (uint8_t)s_parser.param); s_st = St::IDLE; }
      }
    }
  }
  switch (s_st) {
    case St::IDLE:
      if (s_qLen) {
        s_cur = s_queue[s_qHead];
        s_qHead = (s_qHead + 1) % proto::MAX_PLAY_IDS;
        s_qLen--;
        s_finishedFlag = false;
        send(dfp::CMD_PLAY_MP3, s_cur);
        s_playSentMs = millis();
        s_st = St::STARTING;
        s_stMs = now;
      }
      break;
    case St::STARTING:
      // BUSY known to be unwired: do not wait DFP_START_TIMEOUT_MS on every track (letters would take 1.5 s each)
      if (PIN_DFP_BUSY < 0 || s_busyUnwired || busy()) {
        if (busy()) s_busySeen = true;
        s_st = St::PLAYING; s_stMs = now; s_busyHighMs = 0; pushEv(proto::AUD_STARTED, s_cur);
      } else if (now - s_stMs > DFP_START_TIMEOUT_MS) {
        if (!s_answered) { pushEv(proto::AUD_ERROR, s_cur, proto::AUDR_NO_ANSWER); s_st = St::IDLE; }
        else if (s_busySeen) { pushEv(proto::AUD_ERROR, s_cur, proto::AUDR_NOT_STARTED); s_st = St::IDLE; }
        else {   // module is alive and reported no error, BUSY never moved: assume BUSY is not wired
          if (!s_busyUnwired) Serial.println("[DFP] pin BUSY tidak pernah turun: dianggap tidak tersambung");
          s_busyUnwired = true;
          s_st = St::PLAYING; s_stMs = now; pushEv(proto::AUD_STARTED, s_cur);
        }
      }
      break;
    case St::PLAYING: {
      bool done = s_finishedFlag;
      if (PIN_DFP_BUSY >= 0 && !s_busyUnwired) {
        if (!busy()) { if (!s_busyHighMs) s_busyHighMs = now; else if (now - s_busyHighMs > 150) done = true; }
        else s_busyHighMs = 0;
      }
      if (done) { pushEv(proto::AUD_DONE, s_cur); s_st = St::IDLE; }
      else if (now - s_stMs > DFP_TRACK_TIMEOUT_MS) {
        if (s_busyUnwired) pushEv(proto::AUD_DONE, s_cur);   // no BUSY and no "finished" message: give up quietly
        else pushEv(proto::AUD_ERROR, s_cur, proto::AUDR_TIMEOUT);
        send(dfp::CMD_STOP, 0);
        s_st = St::IDLE;
      }
      break;
    }
  }
}

bool popEvent(uint8_t& state, uint16_t& id, uint8_t& reason) {
  if (!s_evLen) return false;
  state = s_ev[s_evHead].state;
  id = s_ev[s_evHead].id;
  reason = s_ev[s_evHead].reason;
  s_evHead = (s_evHead + 1) % 8;
  s_evLen--;
  return true;
}

}  // namespace audio

#else   // left watch: no audio
namespace audio {
const char* reasonText(uint8_t) { return ""; }
void begin() {}
uint8_t play(const uint16_t*, uint8_t, bool) { return proto::ACK_UNSUPPORTED; }
void stop() {}
void setVolume(uint8_t) {}
uint8_t volume() { return 0; }
void service(uint32_t) {}
bool popEvent(uint8_t&, uint16_t&, uint8_t&) { return false; }
bool playing() { return false; }
uint8_t readyState(uint16_t& files) { files = 0; return 0; }
}  // namespace audio
#endif
