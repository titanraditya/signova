#pragma once
// State machine antrean pemutaran DFPlayer. Logika murni: IO disuntikkan, waktu dari parameter `now` (ms).
// Diuji di PC dengan pemain palsu. Digunakan oleh PlaybackTask (playback.cpp).
#include <stdint.h>

struct PlayerIO {
  virtual bool busyLow() = 0;               // pin BUSY LOW = sedang memutar
  virtual void sendPlay(uint16_t track) = 0;
  virtual void sendStop() = 0;
  virtual ~PlayerIO() {}
};

struct PbConfig {
  uint32_t minCmdGapMs = 60;       // jeda minimum antar perintah UART
  uint32_t startTimeoutMs = 700;   // BUSY harus LOW dalam waktu ini setelah PLAY, jika tidak: file dianggap gagal
  uint32_t busyHighStableMs = 80;  // BUSY HIGH stabil sebelum dianggap selesai
  uint32_t wordGapMs = 20;         // jeda antar item
  uint32_t maxItemMs = 15000;      // batas durasi satu item
  uint32_t stopSettleMs = 120;     // tunggu setelah STOP sebelum mulai lagi
  bool     useBusyPin = true;      // false: pakai frame 0x3D (selesai) dan asumsi mulai setelah startAssumeMs
  uint32_t startAssumeMs = 150;
};

enum PbEvType : uint8_t { PBE_STARTED = 1, PBE_ITEM_DONE = 2, PBE_ALL_DONE = 3, PBE_ERROR = 4, PBE_STOPPED = 5 };
enum PbErr : uint8_t { PBERR_NO_START = 1, PBERR_TIMEOUT = 2, PBERR_DFP = 3 };
struct PbEvent { uint8_t type; uint8_t arg; uint16_t id; };

constexpr uint8_t PB_QUEUE_MAX = 32;

class PlaybackFsm {
 public:
  PlaybackFsm(PlayerIO& io, const PbConfig& cfg) : _io(io), _cfg(cfg) {}

  // return jumlah ID yang diterima (kurang dari n jika antrean penuh)
  uint8_t enqueue(const uint16_t* ids, uint8_t n, bool replace, uint32_t now) {
    if (replace) stopInternal(now, false);
    uint8_t acc = 0;
    for (uint8_t i = 0; i < n && _qn < PB_QUEUE_MAX; i++) { _q[(_qh + _qn) % PB_QUEUE_MAX] = ids[i]; _qn++; acc++; }
    return acc;
  }
  void stop(uint32_t now) { stopInternal(now, true); }
  void onFinishedFrame() { _finished = true; }                 // frame 0x3D (mode tanpa pin BUSY)
  void onDfpError(uint8_t rawCode) { _errCode = rawCode; _errFlag = true; }

  void tick(uint32_t now) {
    switch (_state) {
      case IDLE: tryStart(now); break;
      case GAP:
        if (now - _t0 >= _cfg.wordGapMs) { _state = IDLE; tryStart(now); }
        break;
      case WAIT_START: {
        if (_errFlag) { _errFlag = false; emit(PBE_ERROR, PBERR_DFP, _cur); toGap(now); break; }
        bool started = _cfg.useBusyPin ? _io.busyLow() : (now - _tStart >= _cfg.startAssumeMs);
        if (started) { _state = PLAYING; _playStart = now; _highTracking = false; emit(PBE_STARTED, 0, _cur); break; }
        if (now - _tStart >= _cfg.startTimeoutMs) { emit(PBE_ERROR, PBERR_NO_START, _cur); toGap(now); }
        break; }
      case PLAYING: {
        if (_errFlag) { _errFlag = false; emit(PBE_ERROR, PBERR_DFP, _cur); toGap(now); break; }
        if (now - _playStart >= _cfg.maxItemMs) {
          emit(PBE_ERROR, PBERR_TIMEOUT, _cur);
          _stopPending = true; _state = STOPPING; _t0 = now;     // sisa antrean tetap dilanjutkan setelah settle
          break;
        }
        bool done = false;
        if (_cfg.useBusyPin) {
          if (_io.busyLow()) _highTracking = false;
          else if (!_highTracking) { _highTracking = true; _highSince = now; }
          else if (now - _highSince >= _cfg.busyHighStableMs) done = true;
        } else done = _finished;
        if (done) {
          emit(PBE_ITEM_DONE, 0, _cur);
          if (_qn == 0) emit(PBE_ALL_DONE, 0, 0);
          toGap(now);
        }
        break; }
      case STOPPING:
        if (_stopPending) {
          if (gapOk(now)) { _io.sendStop(); markCmd(now); _stopPending = false; _t0 = now; }
        } else if (now - _t0 >= _cfg.stopSettleMs) _state = IDLE;
        break;
    }
  }

  bool active() const { return _state != IDLE || _qn > 0; }
  uint8_t queued() const { return _qn; }
  uint16_t current() const { return (_state == WAIT_START || _state == PLAYING) ? _cur : 0; }
  bool popEvent(PbEvent& e) {
    if (_en == 0) return false;
    e = _ev[_eh]; _eh = (uint8_t)((_eh + 1) % EVN); _en--; return true;
  }

 private:
  enum State : uint8_t { IDLE, WAIT_START, PLAYING, GAP, STOPPING };
  static constexpr uint8_t EVN = 16;

  void emit(uint8_t t, uint8_t a, uint16_t id) {
    if (_en == EVN) { _eh = (uint8_t)((_eh + 1) % EVN); _en--; }   // buang yang paling lama
    _ev[(_eh + _en) % EVN] = PbEvent{t, a, id}; _en++;
  }
  void toGap(uint32_t now) { _state = GAP; _t0 = now; }
  bool gapOk(uint32_t now) const { return !_anyCmd || now - _lastCmd >= _cfg.minCmdGapMs; }
  void markCmd(uint32_t now) { _lastCmd = now; _anyCmd = true; }
  void tryStart(uint32_t now) {
    if (_qn == 0 || !gapOk(now)) return;
    _cur = _q[_qh]; _qh = (uint8_t)((_qh + 1) % PB_QUEUE_MAX); _qn--;
    _io.sendPlay(_cur); markCmd(now); _tStart = now;
    _state = WAIT_START; _errFlag = false; _finished = false;
  }
  void stopInternal(uint32_t now, bool notify) {
    bool wasActive = active();
    _qh = 0; _qn = 0;
    if (_state == WAIT_START || _state == PLAYING) { _stopPending = true; _state = STOPPING; _t0 = now; }
    else if (_state == GAP) _state = IDLE;
    if (notify && wasActive) emit(PBE_STOPPED, 0, 0);
  }

  PlayerIO& _io; PbConfig _cfg;
  State _state = IDLE;
  uint16_t _q[PB_QUEUE_MAX]; uint8_t _qh = 0, _qn = 0;
  uint16_t _cur = 0;
  uint32_t _t0 = 0, _tStart = 0, _playStart = 0, _highSince = 0, _lastCmd = 0;
  bool _highTracking = false, _stopPending = false, _errFlag = false, _finished = false, _anyCmd = false;
  uint8_t _errCode = 0;
  PbEvent _ev[EVN]; uint8_t _eh = 0, _en = 0;
};
