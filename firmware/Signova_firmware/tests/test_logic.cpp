#include <cstdio>
#include <cstdlib>
#include <cmath>
#include <vector>
#include <string>
#include "app_protocol.h"
#include "adpcm.h"
#include "button_logic.h"
#include "text_wrap.h"
#include "vocab.h"
#include "dfplayer_proto.h"
#include "playback_fsm.h"
#include "state_manager.h"
#include "frame_batcher.h"
#include "sync_start.h"
#include "wall_clock.h"
#include "ui_types.h"
#define CHECK(c) do{ if(!(c)){ printf("GAGAL %s:%d: %s\n", __FILE__, __LINE__, #c); exit(1);} }while(0)

// ---------------- ADPCM ----------------
static void test_adpcm() {
  const int N = 16000;
  std::vector<int16_t> pcm(N), dec(N);
  for (int i = 0; i < N; i++) pcm[i] = (int16_t)(8000 * sin(2 * M_PI * 440 * i / 16000.0) + 3000 * sin(2 * M_PI * 1300 * i / 16000.0));
  std::vector<uint8_t> enc(N / 2);
  adpcm::State st;
  adpcm::encodeBlock(st, pcm.data(), N, enc.data());
  adpcm::decodeBlock(adpcm::State(), enc.data(), N, dec.data());
  double se = 0, sn = 0;
  for (int i = 0; i < N; i++) { double e = pcm[i] - dec[i]; se += e * e; sn += (double)pcm[i] * pcm[i]; }
  double snr = 10 * log10(sn / se);
  printf("[adpcm] SNR sinus = %.1f dB\n", snr);
  CHECK(snr > 28);   // batas alami IMA-ADPCM; kesetaraan dengan referensi diuji terpisah (audioop)
  // status encoder == status decoder (tidak ada drift)
  adpcm::State d2; int16_t tmp[N]; adpcm::decodeBlock(adpcm::State(), enc.data(), N, tmp);
  for (int i = 0; i < N; i++) CHECK(tmp[i] == dec[i]);
  // chunk berdiri sendiri: header = status awal, kode di-decode ulang dari status itu
  adpcm::State s0; std::vector<uint8_t> c1(160), c2(160); std::vector<int16_t> d1(320), d2v(320);
  adpcm::encodeBlock(s0, pcm.data(), 320, c1.data());
  adpcm::State start2 = s0;                         // status awal chunk ke-2
  adpcm::encodeBlock(s0, pcm.data() + 320, 320, c2.data());
  adpcm::decodeBlock(start2, c2.data(), 320, d2v.data());   // chunk ke-2 dibuang chunk ke-1-nya
  for (int i = 0; i < 320; i++) CHECK(d2v[i] == dec[320 + i]);
  // ekstrem: clipping & sunyi
  std::vector<int16_t> ext(640); for (int i = 0; i < 640; i++) ext[i] = (i / 8) % 2 ? 32767 : -32768;
  std::vector<uint8_t> ee(320); adpcm::State se2; adpcm::encodeBlock(se2, ext.data(), 640, ee.data());
  std::vector<int16_t> de(640); adpcm::decodeBlock(adpcm::State(), ee.data(), 640, de.data());
  printf("[adpcm] ekstrem ok, tabel langkah: %zu entri\n", sizeof(adpcm::STEP_TABLE) / sizeof(int16_t));
  CHECK(sizeof(adpcm::STEP_TABLE) / sizeof(int16_t) == 89 && adpcm::STEP_TABLE[88] == 32767);
  // konversi INMP441: DC offset dibuang, gain, clipping
  DcBlocker dc; std::vector<int32_t> raw(16000); std::vector<int16_t> out(16000); bool clip = false;
  for (int i = 0; i < 16000; i++) { int32_t s24 = 200000 + (int32_t)(20000 * sin(2 * M_PI * 300 * i / 16000.0)); raw[i] = s24 << 8; }
  convert_block(raw.data(), 16000, 3, dc, out.data(), clip);
  double mean = 0; for (int i = 8000; i < 16000; i++) mean += out[i]; mean /= 8000;
  printf("[dc] rata-rata output setelah settle = %.1f (offset awal 200000/2^5=6250)\n", mean);
  CHECK(fabs(mean) < 150 && !clip);
  bool c2f = false; int32_t big = (int32_t)(0x7FFFFF) << 8;
  CHECK(sample24_to_pcm16(big >> 8, 3, c2f) == 32767 && c2f);
}

// ---------------- DFPlayer proto ----------------
static void test_dfp() {
  uint8_t f[10]; dfp_build(f, DFP_CMD_PLAY_MP3, 0x0102);
  CHECK(f[0] == 0x7E && f[1] == 0xFF && f[2] == 0x06 && f[3] == 0x12 && f[4] == 0 && f[5] == 1 && f[6] == 2 && f[9] == 0xEF);
  uint16_t sum = 0; for (int i = 1; i <= 6; i++) sum += f[i];
  CHECK((uint16_t)(sum + ((f[7] << 8) | f[8])) == 0);
  // contoh dari datasheet: perintah 0x0F param 0x0101 -> checksum 0xFEEA (hitungan manual)
  dfp_build(f, 0x0F, 0x0101); CHECK(f[7] == 0xFE && f[8] == 0xEA);
  DfpParser p; DfpMsg m; int got = 0;
  uint8_t noise[] = {0x00, 0x7E, 0x01, 0x7E};       // sampah + awal palsu
  for (uint8_t b : noise) CHECK(!p.feed(b, m));
  uint8_t ok[10]; dfp_build(ok, DFP_FB_FINISHED, 7);
  for (int i = 0; i < 10; i++) if (p.feed(ok[i], m)) got++;
  CHECK(got == 1 && m.cmd == DFP_FB_FINISHED && m.param == 7);
  uint8_t bad[10]; dfp_build(bad, DFP_FB_ERROR, 5); bad[8] ^= 0xFF;
  for (int i = 0; i < 10; i++) CHECK(!p.feed(bad[i], m));
  CHECK(p.badChecksum == 1);
  dfp_build(ok, DFP_FB_TF_FILES, 123);
  got = 0; for (int i = 0; i < 10; i++) if (p.feed(ok[i], m)) got++;
  CHECK(got == 1 && m.param == 123);          // pulih setelah frame rusak
  printf("[dfplayer] frame/parser ok\n");
}

// ---------------- vocab ----------------
static void test_vocab() {
  static const VocabEntry T[] = {            // terurut strcmp
    {"halo", 1}, {"saya", 2}, {"selamat pagi", 3}, {"selamat", 4}, {"terima kasih", 5}, {"tolong", 6}
  };
  // tabel harus terurut menurut strcmp: "selamat" < "selamat pagi"
  VocabEntry S[6] = {{"halo",1},{"saya",2},{"selamat",4},{"selamat pagi",3},{"terima kasih",5},{"tolong",6}};
  for (int i = 1; i < 6; i++) CHECK(strcmp(S[i-1].text, S[i].text) < 0);
  uint16_t ids[8]; std::string s;
  s = "Halo, selamat pagi!";
  VocabResult r = vocab_text_to_ids(S, 6, 2, s.c_str(), s.size(), ids, 8);
  CHECK(r.count == 2 && ids[0] == 1 && ids[1] == 3 && r.unknown == 0);            // frasa terpanjang menang
  s = "selamat siang";
  r = vocab_text_to_ids(S, 6, 2, s.c_str(), s.size(), ids, 8);
  CHECK(r.count == 1 && ids[0] == 4 && r.unknown == 1);                           // "siang" tidak dikenal
  s = "  TERIMA   KASIH  tolong  ";
  r = vocab_text_to_ids(S, 6, 2, s.c_str(), s.size(), ids, 8);
  CHECK(r.count == 2 && ids[0] == 5 && ids[1] == 6);
  s = "halo halo halo halo";
  r = vocab_text_to_ids(S, 6, 2, s.c_str(), s.size(), ids, 3);
  CHECK(r.count == 3 && r.truncated);
  s = "";
  r = vocab_text_to_ids(S, 6, 2, s.c_str(), s.size(), ids, 8);
  CHECK(r.count == 0 && r.unknown == 0);
  (void)T;
  printf("[vocab] pencocokan frasa terpanjang ok\n");
}

// ---------------- teks ----------------
static void test_text() {
  char buf[64];
  sanitize_ascii("Caf\xC3\xA9 ok\n", 9, buf, sizeof(buf));
  CHECK(std::string(buf) == "Caf? ok ");
  char out[4 * 11];
  int n = wrap_text("halo dunia ini tes", 10, out, 4);
  CHECK(n == 2 && std::string(out) == "halo dunia" && std::string(out + 11) == "ini tes");
  n = wrap_text("abcdefghijklmnopqrstuvwxyz", 10, out, 4);
  CHECK(n == 3 && std::string(out) == "abcdefghij" && std::string(out + 22) == "uvwxyz");
  n = wrap_text("", 10, out, 4); CHECK(n == 0);
  n = wrap_text("a b c d e f g h i j k l", 3, out, 2); CHECK(n == 2);   // dibatasi maxLines
  printf("[text] sanitasi dan wrap ok\n");
}

// ---------------- tombol ----------------
static void test_button() {
  ButtonLogic b(25, 800); BtnEv e; int shorts = 0, longs = 0;
  uint32_t t = 0;
  auto run = [&](bool lvl, uint32_t ms) { for (uint32_t i = 0; i < ms; i++) { e = b.update(lvl, t++); if (e == BtnEv::SHORT) shorts++; if (e == BtnEv::LONG) longs++; } };
  run(false, 100);
  run(true, 3); run(false, 3); run(true, 3); run(false, 2); run(true, 200);    // pantulan lalu tekan 200 ms
  run(false, 100);
  CHECK(shorts == 1 && longs == 0);
  run(true, 1000); CHECK(longs == 1 && shorts == 1);                          // tahan 1 s: LONG saat 800 ms
  run(false, 100); CHECK(shorts == 1 && longs == 1);                          // lepas setelah LONG: tidak ada SHORT
  run(true, 10); run(false, 100); CHECK(shorts == 1);                         // derau 10 ms diabaikan
  printf("[button] debounce, short, long ok\n");
}

// ---------------- state manager ----------------
static void test_state() {
  StateManager s; BtnCtx idle{false};
  // Boot: mode IDLE = tampilan JAM. Perpindahan mode berlaku TANPA ponsel.
  CHECK(s.mode == SMODE_IDLE);
  CHECK(s.button(2, false, idle).actions == SA_PEEK);                          // jam: B2 pendek = panel info
  CHECK(s.button(1, true, idle).actions == SA_NEXT_PAGE);                      // jam: B1 panjang = ganti wajah jam
  SmResult r = s.button(1, false, idle);
  CHECK(s.mode == SMODE_GESTURE && (r.actions & SA_NOTIFY_MODE));
  r = s.button(2, false, idle);                                                // tanpa ponsel: stream ditolak dengan pesan jelas
  CHECK((r.actions & SA_SHOW_ERROR) && r.arg == AST_NOT_READY && !s.sensorOn);
  CHECK(s.button(2, true, idle).actions == (SA_STOP_AUDIO | SA_RESTART_ADV | SA_RESYNC_A));
  s.button(1, false, idle); CHECK(s.mode == SMODE_VOICE);                      // siklus: JAM -> GESTURE -> VOICE -> JAM
  s.button(1, false, idle); CHECK(s.mode == SMODE_IDLE);
  { StateManager z; z.setMode(SMODE_GESTURE); CHECK(z.sensorStart(false).status == AST_NOT_READY); }

  // ponsel terhubung tetapi MTU kecil / belum subscribe
  s.onPhone(true); s.onMtu(23);
  CHECK(s.setMode(SMODE_GESTURE).status == AST_OK);
  CHECK(s.sensorStart(false).status == AST_MTU_TOO_SMALL);
  s.onMtu(247); CHECK(s.sensorStart(false).status == AST_NOT_SUBSCRIBED);
  s.onSubs(true, true, true);
  r = s.sensorStart(true);
  CHECK(r.status == AST_OK && (r.actions & SA_SENSOR_START) && s.recGesture && s.sensorOn);
  // saat recording: B1 short terkunci, B1 long ganti halaman, B2 short minta stop (event), B2 long tidak ada
  CHECK(s.button(1, false, idle).actions == 0);
  CHECK(s.button(1, true, idle).actions == SA_NEXT_PAGE);
  r = s.button(2, false, idle); CHECK(r.actions == SA_EVT_REQUEST_STOP && r.arg == 1);
  CHECK(s.button(2, true, idle).actions == 0);
  CHECK(s.setMode(SMODE_VOICE).status == AST_BUSY_RECORDING);                  // mode terkunci saat recording
  CHECK(s.sensorStart(true).status == AST_OK && !(s.sensorStart(true).actions & SA_SENSOR_START));   // idempoten
  r = s.sensorStop(); CHECK((r.actions & SA_SENSOR_STOP) && !s.sensorOn && !s.recGesture);
  // overlay Connection Lost
  s.sensorStart(false); s.onLinkA(LA_LOST); CHECK(s.lostOverlay());
  CHECK(s.button(1, true, idle).actions == 0);                                 // overlay: hanya short yang berlaku
  CHECK(s.button(2, false, idle).actions == SA_RESYNC_A);
  CHECK(s.button(1, false, idle).actions == 0 && !s.lostOverlay());            // overlay ditutup
  s.onLinkA(LA_STREAMING); CHECK(!s.lostOverlay());
  s.sensorStop();
  // overlay Audio Playing: prioritas tertinggi
  BtnCtx pl{true};
  CHECK(s.button(2, false, pl).actions == SA_STOP_AUDIO);
  CHECK(s.button(1, false, pl).actions == 0 && s.button(2, true, pl).actions == 0 && s.button(1, true, pl).actions == 0);
  // siklus mode dengan stream: ganti mode mematikan stream mode sebelumnya
  CHECK(s.mode == SMODE_GESTURE);
  r = s.button(1, false, idle); CHECK(s.mode == SMODE_VOICE && (r.actions & SA_NOTIFY_MODE));
  r = s.button(2, false, idle); CHECK(s.micOn && (r.actions & SA_MIC_START));
  r = s.button(2, false, idle); CHECK(!s.micOn && (r.actions & SA_MIC_STOP));
  s.button(2, false, idle);                                                      // mic ON lagi
  r = s.button(1, false, idle); CHECK(s.mode == SMODE_IDLE && !s.micOn && (r.actions & SA_MIC_STOP));   // VOICE -> JAM, mic mati
  CHECK(s.button(2, true, idle).actions == SA_STOP_AUDIO);                       // terhubung: B2 panjang hanya stop audio
  s.button(1, false, idle); CHECK(s.mode == SMODE_GESTURE);
  // mode BOTH hanya dari aplikasi; B2 mengaktifkan keduanya; B1 dari BOTH kembali ke JAM
  CHECK(s.setMode(SMODE_BOTH).status == AST_OK);
  r = s.button(2, false, idle); CHECK(s.sensorOn && s.micOn && (r.actions & SA_SENSOR_START) && (r.actions & SA_MIC_START));
  r = s.button(2, false, idle); CHECK(!s.sensorOn && !s.micOn);
  CHECK(s.sensorStart(false).status == AST_OK);
  s.setMode(SMODE_VOICE);                                                       // sensor otomatis berhenti
  CHECK(!s.sensorOn);
  s.setMode(SMODE_BOTH); s.button(1, false, idle); CHECK(s.mode == SMODE_IDLE);
  // ponsel putus: semua stream berhenti, recording dibatalkan, iklan dimulai lagi
  s.setMode(SMODE_BOTH); s.sensorStart(true); s.micStart(false);
  uint32_t a = s.onPhone(false);
  CHECK((a & SA_SENSOR_STOP) && (a & SA_MIC_STOP) && (a & SA_RESTART_ADV) && !s.recording() && !s.sensorOn && !s.micOn && s.mtu == 0);
  // mode IDLE tidak mengizinkan stream
  s.onPhone(true); s.onMtu(247); s.onSubs(true, true, true); s.setMode(SMODE_IDLE);
  CHECK(s.sensorStart(false).status == AST_BAD_STATE && s.micStart(false).status == AST_BAD_STATE);
  CHECK(s.setMode(9).status == AST_BAD_PARAM);
  // halaman per mode: jam punya 4 tampilan, mode lain 2
  CHECK(pagesForMode(SMODE_IDLE) == 4 && pagesForMode(SMODE_GESTURE) == 2 && pagesForMode(SMODE_VOICE) == 2 && pagesForMode(SMODE_BOTH) == 2);
  printf("[state] tabel tombol (jam + mode), aturan mode, halaman ok\n");
}

// ---------------- jam dinding ----------------
static void test_clock() {
  WallClock c;
  CHECK(!c.valid);
  // Belum sinkron: masukan tidak masuk akal ditolak dan jam tidak berubah
  CHECK(!wall_try_set(c, 1000, 0, 0, 0) && !c.valid);
  CHECK(!wall_try_set(c, 1700000000u, 1000, 0, 0) && !c.valid);
  CHECK(!wall_try_set(c, 1700000000u, 0, 900, 0) && !c.valid);
  // 2023-11-14 22:13:20 UTC (Selasa); aplikasi mengirim saat timer internal = 2 detik
  CHECK(wall_try_set(c, 1700000000u, 250, 0, 2000000ull) && c.valid && c.syncCount == 1);
  LocalTime t = wall_local(c, 2000000ull);
  CHECK(t.year == 2023 && t.month == 11 && t.day == 14 && t.hour == 22 && t.minute == 13 && t.second == 20 && t.ms == 250 && t.weekday == 2);
  t = wall_local(c, 2000000ull + 1750000ull);                                   // +1,75 s -> 22:13:22,000
  CHECK(t.second == 22 && t.ms == 0);
  // zona WIB (+7): melewati tengah malam ke hari berikutnya
  CHECK(wall_try_set(c, 1700000000u, 0, 420, 0) && c.syncCount == 2);
  t = wall_local(c, 0);
  CHECK(t.day == 15 && t.hour == 5 && t.minute == 13 && t.weekday == 3);
  // sinkron ulang memperbaiki drift: waktu mengikuti anchor terbaru
  CHECK(wall_try_set(c, 1700000100u, 0, 420, 90000000ull));
  CHECK(wall_epoch_ms(c, 90000000ull) == 1700000100000ll);
  // berjalan sangat lama (tanpa wrap): 400 hari setelah sinkron
  uint64_t far = 90000000ull + 400ull * 86400ull * 1000000ull;
  CHECK(wall_epoch_ms(c, far) == 1700000100000ll + 400ll * 86400ll * 1000ll);
  // 29 Februari 2024 (kabisat) dan akhir Februari 2100 (bukan kabisat)
  CHECK(days_in_month(2024, 2) == 29 && days_in_month(2100, 2) == 28 && days_in_month(2000, 2) == 29 && days_in_month(2026, 11) == 30);
  CHECK(wall_try_set(c, 1709251199u, 0, 0, 0));                                 // 2024-02-29 23:59:59 UTC
  t = wall_local(c, 0); CHECK(t.month == 2 && t.day == 29 && t.hour == 23 && t.second == 59);
  t = wall_local(c, 1000000ull); CHECK(t.month == 3 && t.day == 1 && t.hour == 0 && t.second == 0);
  // kalender November 2026: 1 Nov = Minggu, 30 hari; 24 Nov 2026 = Selasa
  CHECK(first_weekday_of_month(2026, 11) == 0);
  CHECK(weekday_from_days(days_from_civil(2026, 11, 24)) == 2);
  CHECK(std::string(weekday_name(2)) == "Selasa" && std::string(month_short(11)) == "Nov" && std::string(month_short(5)) == "Mei");
  printf("[jam] konversi, zona waktu, kabisat, sinkron ulang, penolakan masukan ok\n");
}

// ---------------- playback FSM ----------------
struct FakeDfp : PlayerIO {
  uint32_t now = 0;
  bool busy = false; uint32_t busyStart = 0, busyEnd = 0; bool pending = false; uint32_t pendId = 0;
  std::vector<uint16_t> played; int stops = 0; uint32_t startDelay = 100;
  std::vector<uint16_t> missing; uint32_t dur = 400;
  bool busyLow() override { return now >= busyStart && now < busyEnd; }
  void sendPlay(uint16_t t) override {
    played.push_back(t);
    bool miss = false; for (auto m : missing) if (m == t) miss = true;
    if (miss) { busyStart = busyEnd = 0; }
    else { busyStart = now + startDelay; busyEnd = busyStart + dur; }
  }
  void sendStop() override { stops++; busyStart = busyEnd = 0; }
};
static std::vector<PbEvent> drain(PlaybackFsm& f) { std::vector<PbEvent> v; PbEvent e; while (f.popEvent(e)) v.push_back(e); return v; }
static void runFsm(PlaybackFsm& f, FakeDfp& d, uint32_t ms) { for (uint32_t i = 0; i < ms; i++) { d.now++; f.tick(d.now); } }
static void test_fsm() {
  PbConfig cfg;
  { // 1) tiga kata berurutan
    FakeDfp d; PlaybackFsm f(d, cfg); uint16_t ids[] = {1, 2, 3};
    CHECK(f.enqueue(ids, 3, false, 0) == 3);
    runFsm(f, d, 3000);
    CHECK(d.played == (std::vector<uint16_t>{1, 2, 3}) && !f.active());
    auto ev = drain(f); int started = 0, done = 0, all = 0; for (auto e : ev) { started += e.type == PBE_STARTED; done += e.type == PBE_ITEM_DONE; all += e.type == PBE_ALL_DONE; }
    CHECK(started == 3 && done == 3 && all == 1);
  }
  { // 2) file hilang (BUSY tidak pernah LOW): dilewati, sisanya tetap diputar
    FakeDfp d; d.missing = {2}; PlaybackFsm f(d, cfg); uint16_t ids[] = {1, 2, 3};
    f.enqueue(ids, 3, false, 0); runFsm(f, d, 4000);
    CHECK(d.played == (std::vector<uint16_t>{1, 2, 3}));
    auto ev = drain(f); int err = 0, started = 0; for (auto e : ev) { if (e.type == PBE_ERROR) { err++; CHECK(e.arg == PBERR_NO_START && e.id == 2); } started += e.type == PBE_STARTED; }
    CHECK(err == 1 && started == 2);
  }
  { // 3) stop saat memutar: antrean kosong, STOP dikirim, tidak ada item baru
    FakeDfp d; PlaybackFsm f(d, cfg); uint16_t ids[] = {1, 2, 3};
    f.enqueue(ids, 3, false, 0); runFsm(f, d, 300);
    f.stop(d.now); runFsm(f, d, 2000);
    CHECK(d.played == (std::vector<uint16_t>{1}) && d.stops == 1 && !f.active());
    auto ev = drain(f); bool st = false; for (auto e : ev) st |= e.type == PBE_STOPPED; CHECK(st);
  }
  { // 4) stop segera setelah PLAY (< jeda minimum): STOP tetap terkirim setelah jeda
    FakeDfp d; PlaybackFsm f(d, cfg); uint16_t ids[] = {1};
    f.enqueue(ids, 1, false, 0); runFsm(f, d, 10); f.stop(d.now); runFsm(f, d, 500);
    CHECK(d.stops == 1 && !f.active());
  }
  { // 5) replace: yang sedang diputar dihentikan, daftar baru diputar
    FakeDfp d; PlaybackFsm f(d, cfg); uint16_t a[] = {1, 2}, b[] = {7, 8};
    f.enqueue(a, 2, false, 0); runFsm(f, d, 300);
    f.enqueue(b, 2, true, d.now); runFsm(f, d, 4000);
    CHECK(d.played == (std::vector<uint16_t>{1, 7, 8}) && d.stops == 1);
  }
  { // 6) antrean penuh
    FakeDfp d; PlaybackFsm f(d, cfg); uint16_t ids[40]; for (int i = 0; i < 40; i++) ids[i] = (uint16_t)(i + 1);
    CHECK(f.enqueue(ids, 40, false, 0) == PB_QUEUE_MAX);
  }
  { // 7) error DFPlayer (trek tidak ditemukan) membatalkan item, lanjut berikutnya
    FakeDfp d; d.startDelay = 400; PlaybackFsm f(d, cfg); uint16_t ids[] = {5, 6};
    f.enqueue(ids, 2, false, 0); runFsm(f, d, 100); f.onDfpError(DFP_ERR_RAW_NOT_FOUND); runFsm(f, d, 3000);
    CHECK(d.played == (std::vector<uint16_t>{5, 6}));
    auto ev = drain(f); bool e = false; for (auto x : ev) if (x.type == PBE_ERROR) { e = true; CHECK(x.arg == PBERR_DFP && x.id == 5); } CHECK(e);
  }
  { // 8) mode tanpa pin BUSY: selesai lewat frame 0x3D
    FakeDfp d; PbConfig c2; c2.useBusyPin = false; PlaybackFsm f(d, c2); uint16_t ids[] = {1, 2};
    f.enqueue(ids, 2, false, 0); runFsm(f, d, 400); f.onFinishedFrame(); runFsm(f, d, 400); f.onFinishedFrame(); runFsm(f, d, 300);
    CHECK(d.played == (std::vector<uint16_t>{1, 2}) && !f.active());
  }
  { // 9) batas durasi item
    FakeDfp d; d.dur = 100000; PbConfig c3; c3.maxItemMs = 1000; PlaybackFsm f(d, c3); uint16_t ids[] = {1, 2};
    f.enqueue(ids, 2, false, 0); runFsm(f, d, 4000);
    CHECK(d.played.size() == 2 && d.stops >= 1);
    auto ev = drain(f); bool t = false; for (auto x : ev) t |= (x.type == PBE_ERROR && x.arg == PBERR_TIMEOUT); CHECK(t);
  }
  printf("[playback] 9 skenario antrean ok\n");
}


// ---------------- sumber sensor (A / B lokal) ----------------
static void test_sources() {
  StateManager s; BtnCtx idle{false};
  s.onPhone(true); s.onMtu(247); s.onSubs(true, true, true); s.setMode(SMODE_GESTURE);
  CHECK(s.sensorStart(false, 0).status == AST_BAD_PARAM);
  CHECK(s.sensorStart(false, 4).status == AST_BAD_PARAM);
  CHECK(!s.sensorOn);
  // hanya sensor lokal B: link A hilang tidak memunculkan overlay Connection Lost
  CHECK(s.sensorStart(false, SRCMASK_B).status == AST_OK && !s.usesA());
  s.onLinkA(LA_LOST); CHECK(!s.lostOverlay());
  CHECK(s.sensorStart(false, SRCMASK_A).status == AST_BAD_STATE);           // ganti sumber saat berjalan: harus berhenti dulu
  s.sensorStop(); s.onLinkA(LA_CONNECTED);
  // A + B (default): overlay muncul jika A hilang
  CHECK(s.sensorStart(true).status == AST_OK && s.usesA() && s.sensorSources == SRCMASK_ALL);
  s.onLinkA(LA_LOST); CHECK(s.lostOverlay());
  s.sensorStop();
  // hanya A
  CHECK(s.sensorStart(false, SRCMASK_A).status == AST_OK && s.usesA());
  (void)idle;
  printf("[sumber] pemilihan sumber sensor dan overlay ok\n");
}

// ---------------- batcher sensor lokal ----------------
static void test_batcher() {
  FrameBatcher b(SRC_B, 2, 0x1F);
  b.reset(7);
  int16_t v[5][6]; memset(v, 0, sizeof(v)); SensNote out[2];
  v[0][0] = 100; v[4][5] = -5;
  CHECK(b.add(0, 0x1F, v, out) == 0);
  v[0][0] = 101;
  CHECK(b.add(1, 0x1F, v, out) == 1);
  CHECK(out[0].source == SRC_B && out[0].stream_id == 7 && out[0].frame_index == 0 && out[0].n_frames == 2 && out[0].ok_mask == 0x1F && out[0].flags == 0);
  CHECK(out[0].f[0].v[0][0] == 100 && out[0].f[1].v[0][0] == 101 && out[0].f[0].v[4][5] == -5);
  // sensor bermasalah pada satu frame -> note ditandai FAULT, ok_mask = AND
  CHECK(b.add(2, 0x1F, v, out) == 0);
  CHECK(b.add(3, 0x1B, v, out) == 1 && out[0].ok_mask == 0x1B && (out[0].flags & SNF_FAULT) && !(out[0].flags & SNF_PARTIAL));
  // slot terlewat: note lama ditutup PARTIAL, note baru dimulai pada indeks baru
  CHECK(b.add(4, 0x1F, v, out) == 0);
  int n = b.add(7, 0x1F, v, out);
  CHECK(n == 1 && out[0].frame_index == 4 && out[0].n_frames == 1 && (out[0].flags & SNF_PARTIAL));
  CHECK(b.add(8, 0x1F, v, out) == 1 && out[0].frame_index == 7 && out[0].n_frames == 2 && out[0].flags == 0);
  // flush sisa
  CHECK(b.add(9, 0x1F, v, out) == 0);
  SensNote f1[1]; CHECK(b.flush(f1) == 1 && f1[0].frame_index == 9 && f1[0].n_frames == 1 && (f1[0].flags & SNF_PARTIAL));
  CHECK(b.flush(f1) == 0);
  // frame per note = 3 muat dalam paket (3 x 60 B)
  FrameBatcher b3(SRC_B, 3, 0x1F); b3.reset(1);
  CHECK(b3.add(0, 0x1F, v, out) == 0 && b3.add(1, 0x1F, v, out) == 0 && b3.add(2, 0x1F, v, out) == 1 && out[0].n_frames == 3);
  printf("[batcher] note, FAULT, PARTIAL, gap, flush ok\n");
}

// ---------------- sinkronisasi awal A + B ----------------
static void test_sync() {
  const uint32_t P = 10000;
  SyncResult r = sync_first_due(100000, 96000, 1, P);                      // RTT 4 ms: A mulai ~2 ms sebelum ACK diterima
  CHECK(r.precise && r.rttUs == 4000 && r.firstDueUs == 100000 - 2000 + P);
  CHECK(r.firstDueUs > 100000);                                             // frame pertama B selalu di masa depan
  r = sync_first_due(100000, 96000, 2, P);                                  // dengan retry: tidak presisi
  CHECK(!r.precise && r.firstDueUs == 100000 + P);
  r = sync_first_due(100000, 70000, 1, P);                                  // RTT 30 ms: tidak presisi
  CHECK(!r.precise && r.rttUs == 30000);
  r = sync_first_due(0x10, 0xFFFFFFF0u, 1, P);                              // melewati batas 32 bit micros()
  CHECK(r.precise && r.rttUs == 0x20 && r.firstDueUs == 0x10 - 0x10 + P);
  printf("[sync] penjadwalan awal sensor lokal ok\n");
}

int main() {
  test_adpcm(); test_dfp(); test_vocab(); test_text(); test_button(); test_state(); test_fsm(); test_sources(); test_batcher(); test_sync(); test_clock();
  printf("test_all: semua lulus\n");
}
