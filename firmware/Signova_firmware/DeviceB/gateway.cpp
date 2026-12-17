#include "gateway.h"
#include "config.h"
#include "protocol.h"
#include "app_protocol.h"
#include "sensor_note.h"
#include "state_manager.h"
#include "espnow_manager.h"
#include "stream_tracker.h"
#include "ble_link.h"
#include "audio_capture.h"
#include "playback.h"
#include "local_sensors.h"
#include "sync_start.h"
#include "vocab.h"
#include "vocabulary.h"
#include "text_wrap.h"
#include "wall_clock.h"
#include <esp_timer.h>

static_assert(sizeof(SensorNoteHdr) + DEFAULT_FRAMES_PER_PKT * sizeof(FramePayload) + 3 <= APP_MIN_MTU,
              "notifikasi sensor harus muat dalam MTU minimum (kurangi DEFAULT_FRAMES_PER_PKT)");
static_assert(sizeof(SensorNoteHdr) + LOCAL_FRAMES_PER_NOTE * sizeof(FramePayload) + 3 <= APP_MIN_MTU,
              "notifikasi sensor lokal harus muat dalam MTU minimum (kurangi LOCAL_FRAMES_PER_NOTE)");

namespace gateway {
namespace {

constexpr uint8_t SENSQ_LEN = 24;     // ±0,5 s per sumber
constexpr uint8_t EVQ_LEN = 16;

struct BtnMsg { uint8_t btn; bool longp; };
struct EvMsg { uint8_t len; uint8_t d[40]; };
struct Pending { bool active; uint8_t cmd, seq, stream, tries; uint32_t lastMs, sentUs; };

// Antrean sensor per sumber: jika BLE macet, buang yang paling lama dan hitung (tidak pernah diam-diam).
struct SensRing {
  SensNote q[SENSQ_LEN];
  uint8_t head = 0, count = 0;
  uint16_t pendingDropped = 0;        // frame dibuang sejak notifikasi terakhir (dilaporkan di header berikutnya)
  uint32_t droppedTotal = 0;
  void clear() { head = 0; count = 0; pendingDropped = 0; }
  void push(const SensNote& n) {
    if (count == SENSQ_LEN) {
      uint8_t d = q[head].n_frames;
      droppedTotal += d;
      uint32_t pd = (uint32_t)pendingDropped + d; pendingDropped = pd > 65535 ? 65535 : (uint16_t)pd;
      head = (uint8_t)((head + 1) % SENSQ_LEN); count--;
    }
    q[(head + count) % SENSQ_LEN] = n; count++;
  }
};

// ===== Semua state di bawah hanya disentuh GatewayTask (pemilik tunggal) -> tanpa mutex =====
QueueHandle_t g_userQ = nullptr, g_btnQ = nullptr, g_snapQ = nullptr;
StateManager sm;
StreamTracker tracker;

// ---- link ke Device A
uint8_t link = LA_NEVER;
bool everSeen = false, aDesired = false, streamAcked = false, localPending = false, printFrames = false, verbose = true;
uint32_t lastRxMs = 0, lastSensorRxMs = 0, lastPingMs = 0, lastStartMs = 0, lastStatMs = 0;
uint8_t aState = DEV_IDLE, aMask = 0, curStream = 0, cmdSeq = 0;
uint16_t aTxDrop = 0;
int8_t lastRssi = 0;
Pending pend = {};
uint32_t wPkts = 0, wMaxIa = 0, wSlowIa = 0, prevRxUs = 0, totBadFmt = 0;
bool havePrev = false;

// ---- sensor lokal B: pelacak kesinambungan untuk flag gap/start
bool localHave = false; uint8_t localStream = 0; uint32_t localExpected = 0;

// ---- antrean ke ponsel
SensRing ringA, ringB;
EvMsg evQ[EVQ_LEN]; uint8_t eqHead = 0, eqCount = 0;
uint32_t notifyFails = 0;
audio::AudioChunk curAudio; bool haveAudio = false;
uint8_t evSeq = 0;

// ---- jam & aktivitas (UI)
WallClock clk;
uint32_t peekUntil = 0, lastActivityMs = 0;
uint16_t activity = 0;
void markActivity() { activity++; lastActivityMs = millis(); }

// ---- UI
uint8_t page = 0;
char uiText[UI_TEXT_MAX] = "";
char uiError[UI_ERR_MAX] = "";
uint16_t textVersion = 0, errorVersion = 0;
bool statusDirty = false, lastMuted = false;
uint32_t lastStatusMs = 0, lastUiMs = 0;

const char* linkName(uint8_t l) {
  switch (l) { case LA_NEVER: return "NEVER"; case LA_CONNECTED: return "CONNECTED"; case LA_STREAMING: return "STREAMING"; default: return "LOST"; }
}

// ================= pesan ke ponsel =================
void queueEvent(const uint8_t* d, uint8_t n) {
  if (!sm.phone || n > sizeof(EvMsg::d)) return;                  // tanpa ponsel tidak ada gunanya
  if (eqCount == EVQ_LEN) { eqHead = (uint8_t)((eqHead + 1) % EVQ_LEN); eqCount--; }
  EvMsg& e = evQ[(eqHead + eqCount) % EVQ_LEN];
  e.len = n; memcpy(e.d, d, n); eqCount++;
}
void evSimple(uint8_t code, uint8_t a, uint16_t b) {
  uint8_t m[6] = {AEV_EVENT, evSeq++, code, a, (uint8_t)(b & 0xFF), (uint8_t)(b >> 8)};
  queueEvent(m, sizeof(m));
}
void evSync(uint8_t kind, uint32_t rttUs) {
  uint32_t v = rttUs / 10;
  evSimple(EV_SYNC, kind, v > 65535 ? 65535 : (uint16_t)v);
  Serial.printf("[SYNC] sumber A+B: %s, rtt=%lu us\n", kind == 1 ? "presisi" : (kind == 2 ? "hanya B" : "TIDAK presisi (retry)"), (unsigned long)rttUs);
}
void sendAck(uint8_t cmd, uint8_t seq, uint8_t status) {
  uint8_t m[4] = {AEV_ACK, seq, cmd, status};
  queueEvent(m, sizeof(m));
}
void setError(const char* msg) {
  strncpy(uiError, msg, UI_ERR_MAX - 1); uiError[UI_ERR_MAX - 1] = 0;
  errorVersion++;
  Serial.printf("[UI] error: %s\n", uiError);
}
const char* statusText(uint8_t st) {
  switch (st) {
    case AST_BAD_STATE: return "MODE TIDAK SESUAI"; case AST_BUSY_RECORDING: return "SEDANG REKAM";
    case AST_MTU_TOO_SMALL: return "MTU HP KECIL"; case AST_NOT_SUBSCRIBED: return "HP BELUM SUBSCRIBE";
    case AST_NOT_READY: return "HP BELUM TERHUBUNG"; default: return "ERROR";
  }
}

void sendStatus() {
  if (!sm.phone || !sm.evtSub) return;
  uint8_t m[2 + sizeof(StatusPayload)];
  StatusPayload p = {};
  p.mode = sm.mode;
  p.flags = (sm.sensorOn ? STF_SENSOR : 0) | (sm.micOn ? STF_MIC : 0) | (audio::muted() ? STF_MIC_MUTED : 0) |
            (sm.recGesture ? STF_REC_GESTURE : 0) | (sm.recVoice ? STF_REC_VOICE : 0) | (playback::active() ? STF_PLAYING : 0) | (clk.valid ? STF_TIME_SYNCED : 0);
  p.link_a = link; p.a_ok_mask = aMask; p.play_queue = playback::queued(); p.volume = playback::volume();
  p.mtu = ble::mtu(); p.uptime_s = millis() / 1000;
  p.frames_lost_a = tracker.framesLost(); p.frames_dropped_b = ringA.droppedTotal + ringB.droppedTotal; p.audio_overruns = audio::overruns();
  p.a_tx_drop = aTxDrop; p.stream_id = tracker.streamId(); p.rssi_a = lastRssi; p.b_ok_mask = localsensors::okMask();
  m[0] = AEV_STATUS; m[1] = evSeq++;
  memcpy(m + 2, &p, sizeof(p));
  queueEvent(m, sizeof(m));
}

void sendHello(uint8_t seq) {
  uint8_t m[2 + sizeof(HelloPayload)];
  HelloPayload h = {};
  h.proto_ver = APP_PROTO_VER; h.fw_major = FW_VER_MAJOR; h.fw_minor = FW_VER_MINOR;
  h.caps = CAP_SENSOR | CAP_MIC | CAP_OLED | CAP_DFPLAYER | CAP_VOCAB_TEXT | CAP_LOCAL_SENSORS | CAP_CLOCK;
  h.sensor_rate_hz = APP_SENSOR_RATE_HZ; h.audio_rate_hz = APP_AUDIO_RATE_HZ;
  h.frames_per_note = DEFAULT_FRAMES_PER_PKT; h.chunk_ms = APP_AUDIO_CHUNK_MS;
  h.max_playlist = APP_MAX_PLAYLIST; h.max_text = APP_MAX_TEXT; h.vocab_count = (uint16_t)VOCAB_COUNT;
  m[0] = AEV_HELLO; m[1] = seq;
  memcpy(m + 2, &h, sizeof(h));
  queueEvent(m, sizeof(m));
}

// ================= link Device A (ESP-NOW) =================
void sendCmdPkt(uint8_t cmd, uint8_t seq, uint8_t stream) {
  CmdPkt c = {};
  c.ver = PROTO_VER; c.type = MSG_CMD; c.cmd = cmd; c.cmd_seq = seq; c.stream_id = stream;
  c.n_frames = DEFAULT_FRAMES_PER_PKT; c.rate_hz = DEFAULT_RATE_HZ;
  espnow::send(&c, sizeof(c));
}
void issue(uint8_t cmd, uint8_t stream) {          // perintah baru menggantikan yang pending
  pend.active = true; pend.cmd = cmd; pend.seq = ++cmdSeq; pend.stream = stream;
  pend.tries = 1; pend.lastMs = millis(); pend.sentUs = micros();
  sendCmdPkt(cmd, pend.seq, stream);
}

// START ke A. Jika sensor lokal B ikut, B baru mulai saat ACK diterima agar frame 0 kedua sumber selaras (lihat onAck).
void requestStart() {
  curStream++;                                      // satu stream_id untuk KEDUA sumber; frame_index mulai dari 0
  streamAcked = false; lastStartMs = millis();
  tracker.reset(); havePrev = false; localHave = false;
  if (sm.sensorSources & SRCMASK_B) { localsensors::stop(); localPending = true; }
  issue(CMD_START, curStream);
  Serial.printf("[GW] START A diminta, stream_id=%u\n", curStream);
}

void startSensors() {
  localHave = false;
  if (sm.sensorSources & SRCMASK_A) { aDesired = true; requestStart(); return; }
  aDesired = false; streamAcked = false; curStream++;                       // hanya sensor lokal B
  localsensors::start(curStream, micros() + SAMPLE_PERIOD_US);
  evSync(2, 0);
}
void stopSensors() {
  aDesired = false; streamAcked = false; localPending = false;
  localsensors::stop();
  issue(CMD_STOP, curStream);                                               // idempoten di A
}
void clearSensorQ() { ringA.clear(); ringB.clear(); localsensors::flush(); }

void onSensor(const espnow::RxItem& it) {
  if (it.len < sizeof(PktHeader)) { totBadFmt++; return; }
  PktHeader h;
  memcpy(&h, it.data, sizeof(h));
  if (h.type != MSG_SENSOR_DATA || h.n_frames < 1 || h.n_frames > MAX_FRAMES_PER_PKT ||
      it.len != sizeof(PktHeader) + (size_t)h.n_frames * sizeof(FramePayload)) { totBadFmt++; return; }

  if (havePrev) {
    uint32_t ia = it.rx_us - prevRxUs;
    if (ia > wMaxIa) wMaxIa = ia;
    if (ia > SLOW_IA_US) wSlowIa++;
  }
  prevRxUs = it.rx_us; havePrev = true;
  wPkts++;
  aState = DEV_STREAMING; aMask = h.ok_mask; aTxDrop = h.tx_drop; lastSensorRxMs = millis();

  uint32_t lostBefore = tracker.framesLost(), streamsBefore = tracker.streams();
  bool fresh = tracker.onPacket(h.stream_id, h.frame_index, h.n_frames);
  if (!fresh) return;                               // duplikat/terlambat dibuang
  bool gap = tracker.framesLost() > lostBefore, start = tracker.streams() != streamsBefore;

  if (sm.sensorOn && (sm.sensorSources & SRCMASK_A) && sm.phone && ble::sensorSubscribed()) {
    SensNote n;
    n.source = SRC_A; n.stream_id = h.stream_id; n.n_frames = h.n_frames; n.ok_mask = h.ok_mask; n.frame_index = h.frame_index;
    n.flags = (uint8_t)((h.flags & (SNF_FAULT | SNF_TX_FAIL | SNF_PARTIAL)) | (gap ? SNF_GAP_BEFORE : 0) | (start ? SNF_STREAM_START : 0));
    memcpy(n.f, it.data + sizeof(PktHeader), (size_t)h.n_frames * sizeof(FramePayload));
    ringA.push(n);
  }

  if (printFrames && (h.frame_index % PRINT_EVERY_N_FRAMES) == 0) {
    FramePayload fp;
    memcpy(&fp, it.data + sizeof(PktHeader), sizeof(fp));
    char buf[360];
    int n = snprintf(buf, sizeof(buf), "D,A,%u,%lu,0x%02X,f=0x%02X", h.stream_id, (unsigned long)h.frame_index, h.ok_mask, h.flags);
    for (uint8_t i = 0; i < PROTO_FINGERS && n > 0 && n < (int)sizeof(buf) - 8; i++)
      for (uint8_t k = 0; k < 6 && n < (int)sizeof(buf) - 8; k++) n += snprintf(buf + n, sizeof(buf) - n, ",%d", fp.v[i][k]);
    Serial.println(buf);
  }
}

// Note dari sensor lokal B -> antrean ponsel (dengan flag start/gap dihitung dari kesinambungan frame_index)
void forwardLocal() {
  SensNote n;
  while (localsensors::popNote(n)) {
    bool fwd = sm.sensorOn && (sm.sensorSources & SRCMASK_B) && sm.phone && ble::sensorSubscribed();
    if (!fwd) continue;
    bool start = !localHave || n.stream_id != localStream;
    bool gap = !start && n.frame_index != localExpected;
    if (start) n.flags |= SNF_STREAM_START;
    if (gap) n.flags |= SNF_GAP_BEFORE;
    localHave = true; localStream = n.stream_id; localExpected = n.frame_index + n.n_frames;
    ringB.push(n);
    if (printFrames && (n.frame_index % PRINT_EVERY_N_FRAMES) == 0) {
      char buf[360];
      int k = snprintf(buf, sizeof(buf), "D,B,%u,%lu,0x%02X,f=0x%02X", n.stream_id, (unsigned long)n.frame_index, n.ok_mask, n.flags);
      for (uint8_t i = 0; i < PROTO_FINGERS && k > 0 && k < (int)sizeof(buf) - 8; i++)
        for (uint8_t j = 0; j < 6 && k < (int)sizeof(buf) - 8; j++) k += snprintf(buf + k, sizeof(buf) - k, ",%d", n.f[0].v[i][j]);
      Serial.println(buf);
    }
  }
}

void onHeartbeat(const espnow::RxItem& it) {
  if (it.len < sizeof(HeartbeatPkt)) { totBadFmt++; return; }
  HeartbeatPkt hb;
  memcpy(&hb, it.data, sizeof(hb));
  aState = hb.state; aMask = hb.ok_mask; aTxDrop = hb.tx_drop;
}

void onAck(const espnow::RxItem& it) {
  if (it.len < sizeof(AckPkt)) { totBadFmt++; return; }
  AckPkt a;
  memcpy(&a, it.data, sizeof(a));
  if (!pend.active || a.cmd_seq != pend.seq || a.cmd != pend.cmd) return;
  pend.active = false;
  aMask = a.ok_mask;
  Serial.printf("[GW] ACK A cmd=%u seq=%u status=%u ok_mask=0x%02X (percobaan %u, rtt=%lu us)\n", a.cmd, a.cmd_seq, a.status,
                a.ok_mask, pend.tries, (unsigned long)(it.rx_us - pend.sentUs));
  if (a.cmd == CMD_START) {
    if (a.status == ACK_OK) {
      streamAcked = true; aState = DEV_STREAMING; lastSensorRxMs = millis();
      if (localPending && (sm.sensorSources & SRCMASK_B)) {                  // mulai sensor lokal selaras dengan awal sampling A
        SyncResult r = sync_first_due(it.rx_us, pend.sentUs, pend.tries, SAMPLE_PERIOD_US);
        localsensors::start(pend.stream, r.firstDueUs);
        localPending = false;
        evSync(r.precise ? 1 : 0, r.rttUs);
      }
    } else { aDesired = false; localPending = false; setError("A TOLAK START"); }
  } else if (a.cmd == CMD_STOP) { streamAcked = false; aState = DEV_IDLE; }
}

void handleRx(const espnow::RxItem& it) {
  lastRxMs = millis(); everSeen = true; lastRssi = it.rssi;
  switch (it.data[1]) {
    case MSG_SENSOR_DATA: onSensor(it); break;
    case MSG_HEARTBEAT: onHeartbeat(it); break;
    case MSG_ACK: onAck(it); break;
    default: totBadFmt++;
  }
}

void processPending(uint32_t now) {
  if (!pend.active || now - pend.lastMs < CMD_RETRY_MS) return;
  if (pend.tries >= CMD_MAX_TRIES) {
    Serial.printf("[GW] ERROR: cmd A=%u seq=%u tanpa ACK setelah %u percobaan\n", pend.cmd, pend.seq, pend.tries);
    pend.active = false;
    if (pend.cmd == CMD_START) { aDesired = false; localPending = false; setError("A TIDAK MERESPONS"); evSimple(EV_ERROR, 1, 0); }
    return;
  }
  pend.tries++; pend.lastMs = now; pend.sentUs = micros();
  sendCmdPkt(pend.cmd, pend.seq, pend.stream);
}

void sendPingIfDue(uint32_t now) {
  if (now - lastPingMs < PING_INTERVAL_MS) return;
  lastPingMs = now;
  sendCmdPkt(CMD_PING, ++cmdSeq, curStream);
}

void updateLink(uint32_t now) {
  uint8_t nl;
  bool expectStream = aDesired && streamAcked && aState == DEV_STREAMING;
  if (!everSeen) nl = LA_NEVER;
  else if (expectStream) nl = (now - lastSensorRxMs > A_TIMEOUT_STREAM_MS) ? LA_LOST : LA_STREAMING;
  else nl = (now - lastRxMs > A_TIMEOUT_IDLE_MS) ? LA_LOST : LA_CONNECTED;
  if (nl != link) {
    Serial.printf("[LINK] %s -> %s\n", linkName(link), linkName(nl));
    link = nl;
    sm.onLinkA(nl);
    evSimple(EV_LINK_A, nl, 0);
    statusDirty = true;
  }
}

void autoRestart(uint32_t now) {
  if (aDesired && !pend.active && link == LA_CONNECTED && aState == DEV_IDLE && now - lastStartMs > START_RETRY_GUARD_MS) {
    Serial.println("[GW] A idle padahal diminta streaming -> START ulang (sensor lokal ikut mulai ulang)");
    requestStart();
  }
}

// ================= aksi dari StateManager =================
void applyActions(uint32_t a, uint8_t arg) {
  if (a & SA_SENSOR_STOP)  stopSensors();
  if (a & SA_SENSOR_START) startSensors();
  if (a & SA_MIC_STOP)     audio::setEnabled(false);
  if (a & SA_MIC_START)    audio::setEnabled(true);
  if (a & SA_CLEAR_QUEUES) { clearSensorQ(); audio::flush(); haveAudio = false; }
  if (a & SA_STOP_AUDIO)   playback::stopAll();
  if (a & SA_RESTART_ADV)  ble::startAdvertising();
  if (a & SA_RESYNC_A)     { if (aDesired) requestStart(); else sendCmdPkt(CMD_PING, ++cmdSeq, curStream); }
  if (a & SA_NEXT_PAGE)    page = (uint8_t)((page + 1) % pagesForMode(sm.mode));
  if (a & SA_NOTIFY_MODE)  page = 0;                          // halaman mulai dari awal pada mode baru
  if (a & SA_PEEK)         peekUntil = millis() + PEEK_MS;
  if (a & SA_EVT_REQUEST_STOP) evSimple(EV_BTN_REQUEST_STOP, arg, 0);
  if (a & SA_NOTIFY_MODE)  evSimple(EV_MODE_CHANGED, sm.mode, 0);
  if (a & SA_NOTIFY_STREAM)
    evSimple(EV_STREAM_CHANGED, (uint8_t)((sm.sensorOn ? 1 : 0) | (sm.micOn ? 2 : 0) | (sm.recGesture ? 4 : 0) | (sm.recVoice ? 8 : 0)), 0);
  if (a & SA_SHOW_ERROR)   setError(statusText(arg));
  if (a) statusDirty = true;
}

void appendText(const char* src, size_t n, bool append) {
  markActivity();
  char tmp[APP_MAX_TEXT + 1];
  size_t tn = sanitize_ascii(src, n, tmp, sizeof(tmp));
  if (!append) { memcpy(uiText, tmp, tn + 1); textVersion++; return; }
  size_t cur = strlen(uiText);
  if (cur > 0 && tn > 0 && cur + 1 < UI_TEXT_MAX) uiText[cur++] = ' ';
  if (cur + tn >= UI_TEXT_MAX) {                    // buang bagian paling lama agar muat
    size_t drop = cur + tn - (UI_TEXT_MAX - 1);
    if (drop > cur) drop = cur;
    memmove(uiText, uiText + drop, cur - drop);
    cur -= drop;
    if (tn > UI_TEXT_MAX - 1 - cur) tn = UI_TEXT_MAX - 1 - cur;
  }
  memcpy(uiText + cur, tmp, tn); uiText[cur + tn] = 0;
  textVersion++;
}

void handleAppCommand(const ble::CmdMsg& m) {
  markActivity();
  uint8_t type = m.data[0], seq = m.data[1];
  const uint8_t* p = m.data + 2;
  size_t pl = m.len - 2;
  uint8_t st = AST_OK;
  uint32_t actions = 0; uint8_t arg = 0;
  auto take = [&](const SmResult& r) { st = r.status; actions |= r.actions; arg = r.arg; };

  switch (type) {
    case ACMD_HELLO: sendHello(seq); break;
    case ACMD_PING: { uint8_t pong[2] = {AEV_PONG, seq}; queueEvent(pong, 2); return; }   // PONG menggantikan ACK
    case ACMD_GET_STATUS: statusDirty = true; break;
    case ACMD_SET_TIME: {                           // sinkronisasi jam: satu-satunya sumber waktu
      if (pl < 8) { st = AST_BAD_PARAM; break; }
      uint32_t epoch; uint16_t ms; int16_t tz;
      memcpy(&epoch, p, 4); memcpy(&ms, p + 4, 2); memcpy(&tz, p + 6, 2);
      int64_t before = clk.valid ? wall_epoch_ms(clk, m.rx_us) : 0;
      if (!wall_try_set(clk, epoch, ms, tz, m.rx_us)) { st = AST_BAD_PARAM; break; }
      LocalTime t = wall_local(clk, m.rx_us);
      Serial.printf("[CLOCK] sinkron #%lu: %04d-%02u-%02u %02u:%02u:%02u (UTC%+d:%02d)%s", (unsigned long)clk.syncCount, t.year, t.month, t.day,
                    t.hour, t.minute, t.second, tz / 60, tz < 0 ? -tz % 60 : tz % 60, clk.syncCount > 1 ? "" : "\n");
      if (clk.syncCount > 1) Serial.printf(", koreksi %+lld ms\n", (long long)((int64_t)clk.anchorEpochMs - before));
      statusDirty = true;
      break; }
    case ACMD_SET_MODE: if (pl < 1) st = AST_BAD_PARAM; else take(sm.setMode(p[0])); break;
    case ACMD_SENSOR_START: take(sm.sensorStart(pl >= 1 && (p[0] & 1), pl >= 2 ? p[1] : SRCMASK_ALL)); break;
    case ACMD_SENSOR_STOP: take(sm.sensorStop()); break;
    case ACMD_MIC_START: take(sm.micStart(pl >= 1 && (p[0] & 1))); break;
    case ACMD_MIC_STOP: take(sm.micStop()); break;
    case ACMD_DISPLAY_TEXT:
      if (pl < 1 || pl - 1 > APP_MAX_TEXT) st = AST_BAD_PARAM;
      else appendText((const char*)p + 1, pl - 1, p[0] & 1);
      break;
    case ACMD_PLAY_IDS: {
      if (pl < 2 || p[1] == 0 || p[1] > APP_MAX_PLAYLIST || pl != 2u + 2u * p[1]) { st = AST_BAD_PARAM; break; }
      uint16_t ids[APP_MAX_PLAYLIST];
      bool ok = true;
      for (uint8_t i = 0; i < p[1]; i++) { ids[i] = (uint16_t)(p[2 + 2 * i] | (p[3 + 2 * i] << 8)); if (ids[i] == 0) ok = false; }
      if (!ok) { st = AST_BAD_PARAM; break; }
      if (!playback::play(ids, p[1], !(p[0] & 1))) st = AST_QUEUE_FULL;
      break; }
    case ACMD_PLAY_TEXT: {
      if (pl < 2 || pl - 1 > APP_MAX_TEXT) { st = AST_BAD_PARAM; break; }
      uint16_t ids[APP_MAX_PLAYLIST];
      VocabResult r = vocab_text_to_ids(VOCAB, VOCAB_COUNT, VOCAB_MAX_WORDS, (const char*)p + 1, pl - 1, ids, APP_MAX_PLAYLIST);
      if (r.unknown) evSimple(EV_PLAY_UNKNOWN, r.unknown, 0);
      if (r.count == 0) st = AST_BAD_PARAM;
      else if (!playback::play(ids, r.count, !(p[0] & 1))) st = AST_QUEUE_FULL;
      break; }
    case ACMD_PLAY_STOP: playback::stopAll(); break;
    case ACMD_SET_VOLUME: if (pl < 1 || p[0] > APP_VOLUME_MAX) st = AST_BAD_PARAM; else { playback::setVolume(p[0]); statusDirty = true; } break;
    default: st = AST_UNKNOWN_CMD;
  }
  applyActions(actions, arg);
  sendAck(type, seq, st);
}

void handleButton(const BtnMsg& b) {
  markActivity();
  BtnCtx ctx{playback::active()};
  SmResult r = sm.button(b.btn, b.longp, ctx);
  Serial.printf("[BTN] B%u %s -> aksi 0x%lX\n", b.btn, b.longp ? "long" : "short", (unsigned long)r.actions);
  applyActions(r.actions, r.arg);
}

void handleConn(const ble::ConnEv& e) {
  markActivity();
  switch (e.type) {
    case ble::CE_CONNECTED:
      Serial.println("[BLE] ponsel terhubung");
      sm.onPhone(true);
      break;
    case ble::CE_DISCONNECTED: {
      Serial.println("[BLE] ponsel terputus -> hentikan stream, kosongkan antrean, iklan lagi");
      uint32_t a = sm.onPhone(false);
      eqHead = 0; eqCount = 0;
      applyActions(a, 0);
      break; }
    case ble::CE_MTU:
      sm.onMtu(e.mtu);
      Serial.printf("[BLE] MTU = %u%s\n", e.mtu, e.mtu < APP_MIN_MTU ? "  (< minimum, streaming ditolak)" : "");
      break;
    case ble::CE_SUBS:
      sm.onSubs(e.evt, e.sensor, e.audio);
      Serial.printf("[BLE] subscribe: event=%d sensor=%d audio=%d\n", e.evt, e.sensor, e.audio);
      break;
  }
  statusDirty = true;
}

void handlePlayback(const PbEvent& e) {
  char msg[UI_ERR_MAX];
  switch (e.type) {
    case PBE_STARTED: markActivity(); evSimple(EV_PLAY_STARTED, 0, e.id); break;
    case PBE_ALL_DONE: evSimple(EV_PLAY_DONE, 0, 0); break;
    case PBE_STOPPED: evSimple(EV_PLAY_DONE, 1, 0); break;
    case PBE_ERROR:
      evSimple(EV_PLAY_ERROR, e.arg, e.id);
      snprintf(msg, sizeof(msg), "AUDIO %u: %s", e.id, e.arg == PBERR_NO_START ? "FILE?" : (e.arg == PBERR_TIMEOUT ? "TIMEOUT" : "ERR DFP"));
      setError(msg);
      break;
    default: break;
  }
  statusDirty = true;
}

void debugStream(bool sensor, bool on) {
  sm.debugOverride = true;
  if (on) {                                         // pastikan mode mengizinkan stream yang diminta
    bool s = sm.sensorOn || sensor, mic = sm.micOn || !sensor;
    SmResult r = sm.setMode(s && mic ? SMODE_BOTH : (s ? SMODE_GESTURE : SMODE_VOICE)); applyActions(r.actions, 0);
  }
  SmResult r = sensor ? (on ? sm.sensorStart(false) : sm.sensorStop()) : (on ? sm.micStart(false) : sm.micStop());
  applyActions(r.actions, r.arg);
}

void handleUser(uint8_t uc) {
  switch (uc) {
    case UC_SENSOR_ON: debugStream(true, true); break;
    case UC_SENSOR_OFF: debugStream(true, false); break;
    case UC_MIC_ON: debugStream(false, true); break;
    case UC_MIC_OFF: debugStream(false, false); break;
    case UC_PLAY_TEST: { uint16_t ids[3] = {1, 2, 3}; playback::play(ids, 3, true); break; }
    case UC_STOP_AUDIO: playback::stopAll(); break;
    case UC_RESET_STATS: tracker.reset(); wPkts = wMaxIa = wSlowIa = 0; havePrev = false; ringA.droppedTotal = ringB.droppedTotal = 0;
                         Serial.println("[GW] statistik direset"); break;
    case UC_TOGGLE_PRINT: printFrames = !printFrames; Serial.printf("[GW] print frame = %d\n", printFrames); break;
    case UC_TOGGLE_VERBOSE: verbose = !verbose; Serial.printf("[GW] verbose = %d\n", verbose); break;
    case UC_SCAN: localsensors::requestScan(); break;
    case UC_TIME:
      if (!clk.valid) Serial.println("[CLOCK] belum sinkron (hubungkan aplikasi; tidak ada pengaturan manual)");
      else { LocalTime t = wall_local(clk, (uint64_t)esp_timer_get_time());
             Serial.printf("[CLOCK] %s, %02u %s %04d %02u:%02u:%02u (sinkron terakhir %lu s lalu)\n", weekday_name(t.weekday), t.day, month_short(t.month), t.year,
                           t.hour, t.minute, t.second, (unsigned long)(((uint64_t)esp_timer_get_time() - clk.lastSyncUs) / 1000000ull)); }
      break;
  }
}

// ================= TX ke ponsel =================
// Mengirim satu notifikasi dari ring. Return: 1 terkirim, 0 kosong, -1 stack menolak (macet).
int sendOneSensor(SensRing& r) {
  if (!r.count) return 0;
  const SensNote& n = r.q[r.head];
  uint8_t buf[sizeof(SensorNoteHdr) + MAX_FRAMES_PER_PKT * sizeof(FramePayload)];
  SensorNoteHdr h = {};
  h.source = n.source; h.stream_id = n.stream_id; h.flags = n.flags; h.n_frames = n.n_frames; h.ok_mask = n.ok_mask;
  h.frame_index = n.frame_index; h.dropped_b = r.pendingDropped;
  memcpy(buf, &h, sizeof(h));
  memcpy(buf + sizeof(h), n.f, (size_t)n.n_frames * sizeof(FramePayload));
  if (!ble::notifySensor(buf, sizeof(h) + (size_t)n.n_frames * sizeof(FramePayload))) { notifyFails++; return -1; }
  r.head = (uint8_t)((r.head + 1) % SENSQ_LEN); r.count--; r.pendingDropped = 0;
  return 1;
}

void pumpBle() {
  if (!sm.phone || !ble::connected()) return;

  while (eqCount) {                                 // 1) event/status/ACK diutamakan
    EvMsg& e = evQ[eqHead];
    if (!ble::notifyEvent(e.d, e.len)) { notifyFails++; break; }
    eqHead = (uint8_t)((eqHead + 1) % EVQ_LEN); eqCount--;
  }
  for (uint8_t b = 0; b < 6; b++) {                 // 2) sensor: bergantian A dan B agar adil
    int ra = sendOneSensor(ringA);
    if (ra < 0) break;
    int rb = sendOneSensor(ringB);
    if (rb < 0 || (ra == 0 && rb == 0)) break;
  }
  for (uint8_t b = 0; b < 4; b++) {                 // 3) audio
    if (!haveAudio) haveAudio = audio::popChunk(curAudio);
    if (!haveAudio) break;
    if (!ble::notifyAudio(curAudio.data, curAudio.len)) { notifyFails++; break; }
    haveAudio = false;
  }
}

void publishUi(uint32_t now) {
  UiSnapshot s = {};
  s.mode = sm.mode; s.linkA = link; s.aMask = aMask; s.bMask = localsensors::okMask(); s.page = page;
  s.playQueue = playback::queued(); s.volume = playback::volume();
  s.aUsed = !sm.sensorOn || (sm.sensorSources & SRCMASK_A);
  s.phone = sm.phone; s.sensorOn = sm.sensorOn; s.micOn = sm.micOn; s.micMuted = audio::muted();
  s.recGesture = sm.recGesture; s.recVoice = sm.recVoice; s.playing = playback::active(); s.lostOverlay = sm.lostOverlay();
  s.mtu = ble::mtu(); s.playingId = playback::current(); s.textVersion = textVersion; s.errorVersion = errorVersion;
  s.lostFrames = tracker.framesLost(); s.droppedB = ringA.droppedTotal + ringB.droppedTotal; s.audioOverruns = audio::overruns();
  s.heapMinKb = ESP.getMinFreeHeap() / 1024; s.rssiA = lastRssi;
  s.activity = activity; s.peek = now < peekUntil; s.uptimeS = now / 1000; s.clock = clk;
  memcpy(s.text, uiText, UI_TEXT_MAX); memcpy(s.error, uiError, UI_ERR_MAX);
  xQueueOverwrite(g_snapQ, &s);
}

void printStats(uint32_t now) {
  if (!verbose || now - lastStatMs < STAT_INTERVAL_MS) return;
  lastStatMs = now;
  static uint32_t prevCb = 0;
  uint32_t cb = espnow::rxTotal(), cbDelta = cb - prevCb; prevCb = cb;
  Serial.printf("[RX] link=%s A=%d id=%u pkts/s=%lu | A frames recv=%lu lost=%lu gaps=%lu longest=%lu dupLate=%lu | ia_max_us=%lu slow=%lu | cb/%lus=%lu rssi=%d\n",
                linkName(link), aDesired, tracker.streamId(), (unsigned long)(wPkts / (STAT_INTERVAL_MS / 1000)),
                (unsigned long)tracker.framesRecv(), (unsigned long)tracker.framesLost(), (unsigned long)tracker.gapEvents(),
                (unsigned long)tracker.longestGap(), (unsigned long)tracker.dupLate(), (unsigned long)wMaxIa, (unsigned long)wSlowIa, (unsigned long)(STAT_INTERVAL_MS / 1000), (unsigned long)cbDelta, lastRssi);
  Serial.printf("     B lokal: on=%d mask=0x%02X skipped=%lu lockTO=%lu rd_max_us=%lu noteDrop=%lu\n",
                localsensors::streaming(), localsensors::okMask(), (unsigned long)localsensors::skippedSlots(),
                (unsigned long)localsensors::lockTimeouts(), (unsigned long)localsensors::readMaxUs(), (unsigned long)localsensors::noteDrops());
  Serial.printf("     BLE=%d mtu=%u mode=%u src=%u sens=%d mic=%d rec=%d/%d | qA=%u qB=%u dropA=%lu dropB=%lu audOvr=%lu notifFail=%lu | A mask=0x%02X txDrop=%u | rxQdrop=%lu badFmt=%lu+%lu | heapMin=%lu stackHW=%lu\n",
                sm.phone, ble::mtu(), sm.mode, sm.sensorSources, sm.sensorOn, sm.micOn, sm.recGesture, sm.recVoice, ringA.count, ringB.count,
                (unsigned long)ringA.droppedTotal, (unsigned long)ringB.droppedTotal, (unsigned long)audio::overruns(), (unsigned long)notifyFails,
                aMask, aTxDrop, (unsigned long)espnow::rxQueueDrop(), (unsigned long)espnow::rxBadFmt(), (unsigned long)totBadFmt,
                (unsigned long)ESP.getMinFreeHeap(), (unsigned long)uxTaskGetStackHighWaterMark(nullptr));
  wPkts = wMaxIa = wSlowIa = 0;
}

void gatewayTask(void*) {
  espnow::RxItem it;
  lastStatMs = lastPingMs = lastStatusMs = lastUiMs = lastActivityMs = millis();
  for (;;) {
    if (espnow::popRx(it, pdMS_TO_TICKS(10))) {     // menunggu dengan timeout: tidak busy-loop
      handleRx(it);
      for (uint8_t i = 0; i < 7 && espnow::popRx(it, 0); i++) handleRx(it);
    }
    ble::ConnEv ce;   while (ble::popConnEv(ce)) handleConn(ce);
    ble::CmdMsg cm;   while (ble::popCommand(cm)) handleAppCommand(cm);
    BtnMsg bm;        while (xQueueReceive(g_btnQ, &bm, 0) == pdTRUE) handleButton(bm);
    uint8_t uc;       while (xQueueReceive(g_userQ, &uc, 0) == pdTRUE) handleUser(uc);
    PbEvent pe;       while (playback::popEvent(pe)) handlePlayback(pe);
    forwardLocal();

    uint32_t now = millis();
    processPending(now);
    sendPingIfDue(now);
    updateLink(now);
    autoRestart(now);

    // Standalone (tanpa ponsel): jika tidak ada aktivitas, kembali ke tampilan jam. Dengan ponsel, mode dikendalikan aplikasi.
    if (CLOCK_IDLE_RETURN_MS && !sm.phone && sm.mode != SMODE_IDLE && !sm.recording() && !sm.sensorOn && !sm.micOn &&
        !playback::active() && now - lastActivityMs > CLOCK_IDLE_RETURN_MS) {
      Serial.println("[CLOCK] idle -> kembali ke tampilan jam");
      SmResult r = sm.setMode(SMODE_IDLE);
      applyActions(r.actions, 0);
      lastActivityMs = now;
    }

    bool muted = audio::muted();
    if (muted != lastMuted) { lastMuted = muted; evSimple(EV_MIC_MUTE, muted ? 1 : 0, 0); statusDirty = true; }
    if (statusDirty || now - lastStatusMs >= STATUS_INTERVAL_MS) {
      if (!statusDirty || now - lastStatusMs >= 100) { sendStatus(); lastStatusMs = now; statusDirty = false; }
    }
    pumpBle();
    if (now - lastUiMs >= UI_PUBLISH_MS) { lastUiMs = now; publishUi(now); }
    printStats(now);
  }
}

}  // namespace

bool begin() {
  g_userQ = xQueueCreate(USER_CMD_QUEUE_LEN, sizeof(uint8_t));
  g_btnQ = xQueueCreate(8, sizeof(BtnMsg));
  g_snapQ = xQueueCreate(1, sizeof(UiSnapshot));
  if (!g_userQ || !g_btnQ || !g_snapQ) { Serial.println("[GW] ERROR: gagal membuat queue"); return false; }
  // Tanpa pinning core: tidak ada alasan teknis saat ini.
  if (xTaskCreate(gatewayTask, "gateway", GATEWAY_STACK, nullptr, GATEWAY_PRIO, nullptr) != pdPASS) {
    Serial.println("[GW] ERROR: gagal membuat task");
    return false;
  }
  return true;
}
bool postUser(uint8_t c) { return g_userQ && xQueueSend(g_userQ, &c, 0) == pdTRUE; }
bool postButton(uint8_t btn, bool longPress) { BtnMsg m{btn, longPress}; return g_btnQ && xQueueSend(g_btnQ, &m, 0) == pdTRUE; }
bool snapshot(UiSnapshot& out) { return g_snapQ && xQueuePeek(g_snapQ, &out, 0) == pdTRUE; }

}  // namespace gateway
