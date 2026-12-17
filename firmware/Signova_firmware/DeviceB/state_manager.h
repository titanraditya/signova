#pragma once
// Aturan state perangkat B (mode, stream, recording) dan pemetaan tombol. Logika murni (diuji di PC).
// Ditulis/dibaca HANYA oleh GatewayTask (pemilik tunggal state).
#include <stdint.h>
#include "app_protocol.h"

enum SmAction : uint32_t {
  SA_SENSOR_START = 1u << 0, SA_SENSOR_STOP = 1u << 1, SA_MIC_START = 1u << 2, SA_MIC_STOP = 1u << 3,
  SA_STOP_AUDIO = 1u << 4, SA_RESTART_ADV = 1u << 5, SA_RESYNC_A = 1u << 6, SA_NEXT_PAGE = 1u << 7,
  SA_EVT_REQUEST_STOP = 1u << 8, SA_NOTIFY_MODE = 1u << 9, SA_NOTIFY_STREAM = 1u << 10,
  SA_CLEAR_QUEUES = 1u << 11, SA_SHOW_ERROR = 1u << 12, SA_PEEK = 1u << 13
};
enum LinkAState : uint8_t { LA_NEVER = 0, LA_CONNECTED = 1, LA_STREAMING = 2, LA_LOST = 3 };

struct SmResult { uint8_t status; uint32_t actions; uint8_t arg; };   // arg: SA_EVT_REQUEST_STOP -> 1/2; SA_SHOW_ERROR -> AppStatus
struct BtnCtx { bool playing; };

class StateManager {
 public:
  uint8_t mode = SMODE_IDLE;
  uint8_t sensorSources = SRCMASK_ALL;   // sumber stream gesture yang aktif: bit0 Device A, bit1 sensor lokal B
  bool sensorOn = false, micOn = false, recGesture = false, recVoice = false;
  bool phone = false, evtSub = false, sensorSub = false, audioSub = false;
  uint16_t mtu = 0;
  uint8_t linkA = LA_NEVER;
  bool lostDismissed = false;
  bool debugOverride = false;       // uji bench via Serial tanpa ponsel

  static bool allowsSensor(uint8_t m) { return m == SMODE_GESTURE || m == SMODE_BOTH; }
  static bool allowsMic(uint8_t m) { return m == SMODE_VOICE || m == SMODE_BOTH; }
  bool recording() const { return recGesture || recVoice; }
  bool usesA() const { return sensorOn && (sensorSources & SRCMASK_A); }
  bool lostOverlay() const { return linkA == LA_LOST && usesA() && !lostDismissed; }

  SmResult setMode(uint8_t m) {
    if (m > SMODE_BOTH) return res(AST_BAD_PARAM);
    if (recording()) return res(AST_BUSY_RECORDING);
    uint32_t a = 0;
    if (m != mode) {
      mode = m; a |= SA_NOTIFY_MODE;
      if (sensorOn && !allowsSensor(m)) { sensorOn = false; a |= SA_SENSOR_STOP | SA_CLEAR_QUEUES | SA_NOTIFY_STREAM; }
      if (micOn && !allowsMic(m)) { micOn = false; a |= SA_MIC_STOP | SA_CLEAR_QUEUES | SA_NOTIFY_STREAM; }
    }
    return res(AST_OK, a);
  }
  SmResult sensorStart(bool rec, uint8_t sources = SRCMASK_ALL) {
    if (sources == 0 || (sources & ~SRCMASK_ALL)) return res(AST_BAD_PARAM);
    if (!allowsSensor(mode)) return res(AST_BAD_STATE);
    if (sensorOn && sources != sensorSources) return res(AST_BAD_STATE);   // ganti sumber: hentikan dulu
    uint8_t g = gate(sensorSub); if (g) return res(g);
    uint32_t a = SA_NOTIFY_STREAM;
    if (!sensorOn) a |= SA_SENSOR_START;
    sensorOn = true; sensorSources = sources; recGesture = rec; lostDismissed = false;
    return res(AST_OK, a);
  }
  SmResult sensorStop() {
    uint32_t a = 0;
    if (sensorOn || recGesture) a = SA_SENSOR_STOP | SA_CLEAR_QUEUES | SA_NOTIFY_STREAM;
    sensorOn = false; recGesture = false;
    return res(AST_OK, a);
  }
  SmResult micStart(bool rec) {
    if (!allowsMic(mode)) return res(AST_BAD_STATE);
    uint8_t g = gate(audioSub); if (g) return res(g);
    uint32_t a = SA_NOTIFY_STREAM;
    if (!micOn) a |= SA_MIC_START;
    micOn = true; recVoice = rec;
    return res(AST_OK, a);
  }
  SmResult micStop() {
    uint32_t a = 0;
    if (micOn || recVoice) a = SA_MIC_STOP | SA_CLEAR_QUEUES | SA_NOTIFY_STREAM;
    micOn = false; recVoice = false;
    return res(AST_OK, a);
  }

  // Tabel tombol. Prioritas: overlay Audio Playing > overlay Connection Lost > Recording > konteks normal.
  // Konteks normal berlaku DENGAN maupun TANPA ponsel. Mode IDLE = tampilan jam.
  SmResult button(uint8_t b, bool longPress, const BtnCtx& ctx) {
    if (ctx.playing) {
      if (b == 2 && !longPress) return res(AST_OK, SA_STOP_AUDIO);
      return res(AST_OK);
    }
    if (lostOverlay()) {
      if (b == 1 && !longPress) { lostDismissed = true; return res(AST_OK); }
      if (b == 2 && !longPress) return res(AST_OK, SA_RESYNC_A);
      return res(AST_OK);
    }
    if (recording()) {
      if (b == 1 && longPress) return res(AST_OK, SA_NEXT_PAGE);
      if (b == 2 && !longPress) { SmResult r = res(AST_OK, SA_EVT_REQUEST_STOP); r.arg = recGesture ? 1 : 2; return r; }
      return res(AST_OK);                       // B1 short terkunci saat recording
    }
    if (b == 1 && longPress) return res(AST_OK, SA_NEXT_PAGE);          // halaman: jam (4 tampilan) atau utama/diagnostik
    if (b == 1) return setMode(nextMode(mode));                          // siklus: JAM -> GESTURE -> VOICE -> JAM
    if (b == 2 && longPress) {
      uint32_t a = SA_STOP_AUDIO;
      if (!phone && !debugOverride) a |= SA_RESTART_ADV | SA_RESYNC_A;   // tanpa ponsel: iklan BLE ulang + sinkron A
      return res(AST_OK, a);
    }
    if (mode == SMODE_IDLE) return res(AST_OK, SA_PEEK);                 // jam: panel info singkat
    SmResult r = res(AST_OK);                                            // B2 short: start/stop stream sesuai mode
    if (mode == SMODE_GESTURE) r = sensorOn ? sensorStop() : sensorStart(false);
    else if (mode == SMODE_VOICE) r = micOn ? micStop() : micStart(false);
    else if (mode == SMODE_BOTH) {
      if (sensorOn || micOn) { SmResult s1 = sensorStop(), s2 = micStop(); r = res(AST_OK, s1.actions | s2.actions); }
      else { SmResult s1 = sensorStart(false), s2 = micStart(false); r = res(s1.status ? s1.status : s2.status, s1.actions | s2.actions); }
    }
    if (r.status != AST_OK) { r.actions |= SA_SHOW_ERROR; r.arg = r.status; }
    return r;
  }

  // ---- input dari lingkungan
  uint32_t onPhone(bool connected) {
    uint32_t a = 0;
    phone = connected;
    if (connected) { lostDismissed = false; debugOverride = false; return 0; }
    if (sensorOn || recGesture) a |= SA_SENSOR_STOP;
    if (micOn || recVoice) a |= SA_MIC_STOP;
    sensorOn = micOn = recGesture = recVoice = false;
    evtSub = sensorSub = audioSub = false; mtu = 0;
    a |= SA_CLEAR_QUEUES | SA_RESTART_ADV | SA_NOTIFY_STREAM;
    return a;
  }
  void onMtu(uint16_t m) { mtu = m; }
  void onSubs(bool ev, bool sensor, bool audio) { evtSub = ev; sensorSub = sensor; audioSub = audio; }
  void onLinkA(uint8_t l) { linkA = l; if (l != LA_LOST) lostDismissed = false; }

 private:
  static SmResult res(uint8_t st, uint32_t a = 0) { return SmResult{st, a, 0}; }
  static uint8_t nextMode(uint8_t m) { return m == SMODE_IDLE ? SMODE_GESTURE : (m == SMODE_GESTURE ? SMODE_VOICE : SMODE_IDLE); }
  uint8_t gate(bool subscribed) const {
    if (debugOverride) return AST_OK;
    if (!phone) return AST_NOT_READY;
    if (mtu < APP_MIN_MTU) return AST_MTU_TOO_SMALL;
    if (!evtSub || !subscribed) return AST_NOT_SUBSCRIBED;
    return AST_OK;
  }
};
