// Signova watch firmware (right + left watch, one sketch). See README.md.
// Board: XIAO_ESP32S3, Arduino-ESP32 core 3.x, USB CDC On Boot: Enabled.
// Libraries: NimBLE-Arduino 2.x; right watch: U8g2; DMP mode only: MPU6050 (Electronic Cats).
//
// Tasks: sensor task (core 1, prio 5, 100 Hz) owns the sensors and the fusion;
//        NimBLE host (core 0) only copies into queues; loop() does everything else.
#include "config.h"
#if IS_NODE
// Left 3 ESP, node A / node B: only reads its two sensors and sends them to the hub (node_main.cpp).
#include "node_main.h"
void setup() { node::setup(); }
void loop() { node::loop(); }
#else
#include "protocol.h"
#include "i2c_bus.h"
#include "imu.h"
#include "ble_link.h"
#include "display.h"
#include "audio_player.h"
#include "button_logic.h"
#include "acc_cal.h"
#if IS_3ESP
#include "nodes.h"
#endif

#if HAS_DFPLAYER
#define IS_RIGHT_HELP ", k=tes audio (0001.mp3), p <huruf/nomor>=putar (p CILV = eja C I L V, p 101 = 0101.mp3), +/- volume, d=tes layar"
#else
#define IS_RIGHT_HELP ""
#endif

static bool g_streaming = false;
static bool g_serialStream = false;
static bool g_rawStream = false;          // 'r': raw accelerometer lines for the calibration tool
static uint32_t g_lastRawMs = 0;
static uint8_t g_evSeq = 0;
static uint32_t g_framesSent = 0;
static uint32_t g_lastStatusMs = 0;
static bool g_timeSet = false;
static uint32_t g_epochAtSet = 0, g_msAtSet = 0;
static int16_t g_tzMin = 0;
#if HAS_BUTTONS
static ButtonLogic g_btn[2];
#endif

// ----------------------------------------------------------------- helpers
static uint32_t localSecondsOfDay() {
  int64_t t = (int64_t)g_epochAtSet + (millis() - g_msAtSet) / 1000 + (int64_t)g_tzMin * 60;
  t %= 86400;
  if (t < 0) t += 86400;
  return (uint32_t)t;
}

static void ack(uint8_t cmd, uint8_t seq, uint8_t status) {
  uint8_t p[2] = {cmd, status};
  ble::sendEvent(proto::EV_ACK, seq, p, 2);
}

static void sendStatus() {
  proto::StatusPayload s{};
  s.side = IS_RIGHT ? proto::SIDE_RIGHT : proto::SIDE_LEFT;
  s.fusion = FUSION_MODE == FUSION_MODE_DMP ? proto::FUSION_DMP : proto::FUSION_MAHONY;
  s.ok_mask = imu::okMask();
  s.state = (g_streaming ? 1 : 0) | (imu::biasOk() ? 2 : 0) | (imu::calibrating() ? 4 : 0) |
            (g_timeSet ? 8 : 0) | (audio::playing() ? 16 : 0);
  s.mtu = ble::mtu();
  s.uptime_s = millis() / 1000;
  s.frames_sent = g_framesSent;
  s.notify_fail = ble::notifyFail() + imu::framesDropped();
  s.sample_overrun = imu::overruns();
  ble::sendEvent(proto::EV_STATUS, g_evSeq++, &s, sizeof(s));
}

static void sendHello(uint8_t seq) {
  proto::HelloPayload h{};
  h.proto_ver = proto::VERSION;
  h.side = IS_RIGHT ? proto::SIDE_RIGHT : proto::SIDE_LEFT;
  h.fw_major = FW_MAJOR;
  h.fw_minor = FW_MINOR;
  h.fusion = FUSION_MODE == FUSION_MODE_DMP ? proto::FUSION_DMP : proto::FUSION_MAHONY;
  h.n_sensors = proto::N_SENSORS;
  h.rate_hz = FRAME_RATE_HZ;
  h.caps = (HAS_BUTTONS ? proto::CAP_BUTTONS : 0) | (HAS_OLED ? proto::CAP_OLED : 0) |
           (HAS_DFPLAYER ? proto::CAP_DFPLAYER : 0);
  h.gyro_units = (uint16_t)proto::GYRO_UNITS;
  h.acc_units = (uint16_t)proto::ACC_UNITS;
  h.acc_fs_g = FUSION_MODE == FUSION_MODE_DMP ? 2 : (uint8_t)(2u << MPU_ACCEL_FS);
  h.min_mtu = (uint8_t)proto::MIN_MTU;
  ble::sendEvent(proto::EV_HELLO, seq, &h, sizeof(h));
}

static void setStreaming(bool on, const char* why) {
  if (on == g_streaming) return;
  g_streaming = on;
  Serial.printf("[STREAM] %s (%s)\n", on ? "MULAI" : "BERHENTI", why);
  sendStatus();
}

// ----------------------------------------------------------------- commands
static void handleCommand(const ble::Command& c) {
  const uint8_t cmd = c.data[0], seq = c.data[1];
  const uint8_t* p = c.data + 2;
  const uint8_t n = c.len - 2;
  switch (cmd) {
    case proto::CMD_HELLO: sendHello(seq); ack(cmd, seq, proto::ACK_OK); break;
    case proto::CMD_PING: {
      uint32_t t = micros();
      ble::sendEvent(proto::EV_PONG, seq, &t, 4);
      break;
    }
    case proto::CMD_GET_STATUS: sendStatus(); ack(cmd, seq, proto::ACK_OK); break;
    case proto::CMD_STREAM_START:
      if (ble::mtu() < proto::MIN_MTU) { ack(cmd, seq, proto::ACK_MTU_TOO_SMALL); break; }
      if (!ble::frameSubscribed()) { ack(cmd, seq, proto::ACK_NOT_SUBSCRIBED); break; }
      setStreaming(true, "perintah HP");
      ack(cmd, seq, proto::ACK_OK);
      break;
    case proto::CMD_STREAM_STOP: setStreaming(false, "perintah HP"); ack(cmd, seq, proto::ACK_OK); break;
    case proto::CMD_GYRO_CAL: imu::requestGyroCal(); ack(cmd, seq, proto::ACK_OK); break;
    case proto::CMD_SET_TIME: {
      if (n < 6) { ack(cmd, seq, proto::ACK_BAD_PARAM); break; }
      uint32_t epoch; int16_t tz;
      memcpy(&epoch, p, 4); memcpy(&tz, p + 4, 2);
      if (epoch < 1700000000UL || tz < -720 || tz > 840) { ack(cmd, seq, proto::ACK_BAD_PARAM); break; }
      g_epochAtSet = epoch; g_msAtSet = millis(); g_tzMin = tz; g_timeSet = true;
      ack(cmd, seq, proto::ACK_OK);
      break;
    }
    case proto::CMD_DISPLAY_TEXT:
      if (!HAS_OLED) { ack(cmd, seq, proto::ACK_UNSUPPORTED); break; }
      if (n < 1 || n - 1 > proto::MAX_TEXT) { ack(cmd, seq, proto::ACK_BAD_PARAM); break; }
      display::setText(p + 1, n - 1, p[0] & 1);
      ack(cmd, seq, proto::ACK_OK);
      break;
    case proto::CMD_PLAY: {
      if (!HAS_DFPLAYER) { ack(cmd, seq, proto::ACK_UNSUPPORTED); break; }
      if (n < 2 || n != 2 + 2 * p[1]) { ack(cmd, seq, proto::ACK_BAD_PARAM); break; }
      uint16_t ids[proto::MAX_PLAY_IDS];
      uint8_t k = p[1] > proto::MAX_PLAY_IDS ? 0 : p[1];
      for (uint8_t i = 0; i < k; i++) memcpy(&ids[i], p + 2 + 2 * i, 2);
      ack(cmd, seq, k ? audio::play(ids, k, p[0] & 1) : proto::ACK_BAD_PARAM);
      break;
    }
    case proto::CMD_AUDIO_STOP:
      if (!HAS_DFPLAYER) { ack(cmd, seq, proto::ACK_UNSUPPORTED); break; }
      audio::stop(); ack(cmd, seq, proto::ACK_OK);
      break;
    case proto::CMD_SET_VOLUME:
      if (!HAS_DFPLAYER) { ack(cmd, seq, proto::ACK_UNSUPPORTED); break; }
      if (n != 1 || p[0] > 30) { ack(cmd, seq, proto::ACK_BAD_PARAM); break; }
      audio::setVolume(p[0]); ack(cmd, seq, proto::ACK_OK);
      break;
    default: ack(cmd, seq, proto::ACK_UNKNOWN_CMD);
  }
}

// ----------------------------------------------------------------- serial (USB)
// CSV line, data contract Fase 4:  seq,palm_w..pinky_z,gyro_x..z (rad/s),acc_x..z (m/s^2, incl. gravity)
static void printCsv(const proto::FramePkt& f) {
  char buf[420];
  int k = snprintf(buf, sizeof(buf), "%u", f.seq);
  for (uint8_t i = 0; i < proto::N_SENSORS; i++)
    for (uint8_t j = 0; j < 4; j++) k += snprintf(buf + k, sizeof(buf) - k, ",%.4f", f.q[i][j] / proto::QUAT_UNITS);
  for (uint8_t j = 0; j < 3; j++) k += snprintf(buf + k, sizeof(buf) - k, ",%.3f", f.gyro[j] / proto::GYRO_UNITS);
  for (uint8_t j = 0; j < 3; j++) k += snprintf(buf + k, sizeof(buf) - k, ",%.2f", f.acc[j] / proto::ACC_UNITS);
  Serial.println(buf);
}

static void printAxisCheck() {
  static const char* names[proto::N_SENSORS] = {"palm", "thumb", "index", "middle", "ring", "pinky"};
  sq::Vec3 acc[proto::N_SENSORS], gyro[proto::N_SENSORS];
  sq::Quat q[proto::N_SENSORS];
  imu::snapshot(acc, gyro, q);
  Serial.println("[AXIS] accelerometer (m/s^2, sumbu kontrak). Sumbu yang menunjuk ke ATAS terbaca +9.8");
  for (uint8_t i = 0; i < proto::N_SENSORS; i++) {
    if (!(imu::okMask() & (1u << i))) { Serial.printf("  %-6s : tidak aktif\n", names[i]); continue; }
    const float v[3] = {acc[i].x, acc[i].y, acc[i].z};
    int best = 0;
    for (int k = 1; k < 3; k++) if (fabsf(v[k]) > fabsf(v[best])) best = k;
    Serial.printf("  %-6s : X %+6.2f  Y %+6.2f  Z %+6.2f   -> atas = %c%c\n", names[i], v[0], v[1], v[2],
                  v[best] > 0 ? '+' : '-', "XYZ"[best]);
  }
}

// 'w': which sensor moves? 6 s of live gyro magnitude per sensor, with its TCA channel.
static void wiggleTest() {
  static const char* names[proto::N_SENSORS] = {"palm", "jempol", "telunjuk", "tengah", "manis", "kelingking"};
  Serial.println("[WIGGLE] goyangkan SATU jari/telapak; bar = kecepatan putar (6 s). Format: nama(chN)");
  for (int k = 0; k < 30; k++) {
    sq::Vec3 acc[proto::N_SENSORS], gyro[proto::N_SENSORS];
    sq::Quat q[proto::N_SENSORS];
    imu::snapshot(acc, gyro, q);
    char line[200];
    int n = 0;
    for (uint8_t i = 0; i < proto::N_SENSORS; i++) {
      int bars = (imu::okMask() >> i & 1) ? (int)fminf(8.0f, sq::norm(gyro[i]) * 4.0f) : -1;
      n += snprintf(line + n, sizeof(line) - n, "%s(ch%u) %-8s ", names[i], SENSOR_TCA_CH[i],
                    bars < 0 ? "--" : (bars == 0 ? "." : &"########"[8 - bars]));
    }
    Serial.println(line);
    delay(200);
  }
}

// "A,<6 x ax,ay,az raw chip m/s^2>,<6 x |gyro| rad/s>"  (25 Hz while 'r' is on)
static void printRaw() {
  sq::Vec3 a[proto::N_SENSORS];
  float g[proto::N_SENSORS];
  imu::rawSnapshot(a, g);
  char buf[320];
  int n = snprintf(buf, sizeof(buf), "A");
  for (uint8_t i = 0; i < proto::N_SENSORS; i++) n += snprintf(buf + n, sizeof(buf) - n, ",%.3f,%.3f,%.3f", a[i].x, a[i].y, a[i].z);
  for (uint8_t i = 0; i < proto::N_SENSORS; i++) n += snprintf(buf + n, sizeof(buf) - n, ",%.3f", g[i]);
  Serial.println(buf);
}

static void printAccCal() {
  Serial.printf("[ACC] kalibrasi accelerometer tersimpan untuk channel:");
  uint8_t m = acccal::mask();
  if (!m) Serial.printf(" (belum ada)");
  for (uint8_t ch = 0; ch < 8; ch++) {
    acccal::Cal c;
    if (!acccal::get(ch, c)) continue;
    Serial.printf("\n[ACC]   ch%u offset %+.3f %+.3f %+.3f  skala %.4f %.4f %.4f", ch, c.offset[0], c.offset[1],
                  c.offset[2], c.scale[0], c.scale[1], c.scale[2]);
  }
  Serial.println();
}

// "K <ch> <ox> <oy> <oz> <sx> <sy> <sz>"  or  "K <ch> clear"
static void handleAccCalLine(const char* line) {
  int ch = -1;
  float v[6];
  char word[8] = "";
  if (sscanf(line, " %d %7s", &ch, word) == 2 && strcmp(word, "clear") == 0) {
    acccal::clear((uint8_t)ch);
    Serial.printf("[ACC] dihapus ch%d\n", ch);
    return;
  }
  if (sscanf(line, " %d %f %f %f %f %f %f", &ch, &v[0], &v[1], &v[2], &v[3], &v[4], &v[5]) != 7 || ch < 0 || ch > 7) {
    Serial.println("[ACC] GAGAL: format K <ch> ox oy oz sx sy sz");
    return;
  }
  acccal::Cal c = {{v[0], v[1], v[2]}, {v[3], v[4], v[5]}};
  if (acccal::set((uint8_t)ch, c)) Serial.printf("[ACC] tersimpan ch%d\n", ch);
  else Serial.printf("[ACC] GAGAL ch%d: nilai tidak masuk akal atau flash gagal\n", ch);
}

static void printInfo() {
  Serial.printf("[INFO] Signova %s fw %u.%u, fusi %s, sensor ok 0x%02X (boot 0x%02X), bias %s\n",
                IS_RIGHT ? "KANAN" : "KIRI", FW_MAJOR, FW_MINOR,
                FUSION_MODE == FUSION_MODE_DMP ? "DMP" : "Mahony", imu::okMask(), imu::bootMask(),
                imu::biasOk() ? "ok" : "belum");
  Serial.printf("       BLE %s mtu %u frame-sub %d stream %d | frames %lu notifyFail %lu dropQ %lu overrun %lu reinit %lu i2cErr %lu busRecov %lu\n",
                ble::connected() ? "tersambung" : "iklan", ble::mtu(), ble::frameSubscribed(), g_streaming,
                (unsigned long)g_framesSent, (unsigned long)ble::notifyFail(), (unsigned long)imu::framesDropped(),
                (unsigned long)imu::overruns(), (unsigned long)imu::reinits(), (unsigned long)bus::errors(),
                (unsigned long)bus::recoveries());
#if IS_3ESP
  nodes::printStatus(Serial);
  uint32_t late, total;
  imu::lateStats(late, total);
  Serial.printf("[NODE] frame: jeda %lu ms, data jari ESP-A/B terlambat %lu dari %lu (%.1f %%)%s\n",
                (unsigned long)NODE_FRAME_DELAY_MS, (unsigned long)late, (unsigned long)total,
                total ? 100.0 * late / total : 0.0, total && late * 100 > total ? " -> naikkan NODE_FRAME_DELAY_MS" : "");
#endif
}

#if HAS_DFPLAYER
// "p CILV" spells C I L V (letters A-Z = /MP3/0101..0126, same numbers as app/assets/config/audio_catalog.json),
// "p 101 3" plays 0101 then 0003. Letters and numbers can be mixed; at most proto::MAX_PLAY_IDS tracks.
static void handlePlayLine(const char* line) {
  uint16_t ids[proto::MAX_PLAY_IDS];
  uint8_t n = 0;
  bool bad = false;
  for (const char* c = line; *c && !bad;) {
    if (*c == ' ' || *c == ',') { c++; continue; }
    if (n == proto::MAX_PLAY_IDS) { bad = true; break; }
    if (isdigit((unsigned char)*c)) {
      long v = strtol(c, (char**)&c, 10);
      if (v < 1 || v > 9999) bad = true; else ids[n++] = (uint16_t)v;
    } else if (isalpha((unsigned char)*c)) {
      ids[n++] = AUDIO_LETTER_FIRST + (toupper((unsigned char)*c) - 'A');
      c++;
    } else bad = true;
  }
  if (bad || n == 0) { Serial.printf("[AUDIO] GAGAL: format p CILV / p 101 3 (maks. %u trek)\n", proto::MAX_PLAY_IDS); return; }
  uint8_t st = audio::play(ids, n, false);
  Serial.print("[AUDIO] putar");
  for (uint8_t i = 0; i < n; i++) Serial.printf(" %04u", ids[i]);
  Serial.printf(" (status %u)\n", st);
}
#endif

static void handleSerial() {
  static char line[96];
  static int lineLen = -1;          // >= 0 while collecting a line command ('K' or 'p')
  static char lineCmd = 0;
  while (Serial.available()) {
    char ch = Serial.read();
    if (lineLen >= 0) {             // line command in progress
      if (ch == '\n' || ch == '\r') {
        line[lineLen] = 0; lineLen = -1;
        if (lineCmd == 'K') handleAccCalLine(line);
#if HAS_DFPLAYER
        else handlePlayLine(line);
#endif
      }
      else if (lineLen < (int)sizeof(line) - 1) line[lineLen++] = ch;
      continue;
    }
    switch (ch) {
      case 'K': lineLen = 0; lineCmd = 'K'; break;
#if HAS_DFPLAYER
      case 'p': lineLen = 0; lineCmd = 'p'; break;
#endif
      case 'r': g_rawStream = !g_rawStream; Serial.printf("[RAW] accelerometer mentah %s\n", g_rawStream ? "ON" : "OFF"); break;
      case 's': g_serialStream = !g_serialStream; Serial.printf("[SERIAL] CSV %s\n", g_serialStream ? "ON" : "OFF"); break;
      case 'a': printAxisCheck(); break;
      case 'g': imu::requestGyroCal(); Serial.println("[CAL] kalibrasi gyro: diamkan tangan 2 detik"); break;
      case 'b': imu::printBias(Serial); printAccCal(); break;
      case 'c': imu::scanChannels(Serial); break;
      case 'i': printInfo(); break;
      case 'w': wiggleTest(); break;
#if HAS_DFPLAYER
      case 'k': { uint16_t id = 1; audio::play(&id, 1, false); Serial.println("[AUDIO] putar /MP3/0001.mp3"); break; }
      case '+': case '-': {
        int v = audio::volume() + (ch == '+' ? 1 : -1);
        audio::setVolume(v < 0 ? 0 : v > 30 ? 30 : v);
        Serial.printf("[AUDIO] volume %u/30\n", audio::volume());
        break;
      }
#endif
#if HAS_OLED
      case 'd': { const char* t = "Tes layar Signova kanan"; display::setText((const uint8_t*)t, strlen(t), true); break; }
#endif
      case 'h':
        Serial.println("[HELP] s=CSV 50 Hz on/off, a=cek sumbu, w=sensor mana yang bergerak, g=kalibrasi gyro, b=bias+kalibrasi accel, r=accel mentah, c=scan I2C (+ status ESP-A/ESP-B), i=info"
                       IS_RIGHT_HELP);
        break;
      default: break;
    }
  }
}

// ----------------------------------------------------------------- LED
static void updateLed(uint32_t now) {
  if (PIN_LED < 0) return;
  bool on;
  if (imu::calibrating()) on = (now / 100) % 2;                 // fast blink: keep still
  else if (!ble::connected()) on = (now % 1000) < 80;           // short blip: advertising
  else if (g_streaming) on = true;                              // solid: streaming
  else on = (now % 1000) < 500;                                 // slow blink: connected, idle
  digitalWrite(PIN_LED, on ? LOW : HIGH);                       // active LOW
}

// ----------------------------------------------------------------- setup / loop
void setup() {
  Serial.begin(115200);
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 1500) delay(10);
  if (PIN_LED >= 0) { pinMode(PIN_LED, OUTPUT); digitalWrite(PIN_LED, HIGH); }
  Serial.printf("\n[BOOT] Signova watch %s, fw %u.%u, fusi %s\n", IS_RIGHT ? "KANAN" : "KIRI", FW_MAJOR, FW_MINOR,
                FUSION_MODE == FUSION_MODE_DMP ? "DMP" : "Mahony");

  acccal::begin();
  bus::begin();
#if IS_3ESP
  // BLE first: the hub must find and connect node A / node B before imu::begin() reports the sensors.
  ble::begin(BLE_NAME);
  nodes::begin();
  Serial.printf("[NODE] mencari %s dan %s...\n", NODE_NAME[0], NODE_NAME[1]);
#endif
  if (!imu::begin()) {
    for (;;) { if (PIN_LED >= 0) digitalWrite(PIN_LED, !digitalRead(PIN_LED)); delay(50); }   // config error
  }
  display::begin();
  audio::begin();
#if HAS_BUTTONS
  pinMode(PIN_BTN1, INPUT_PULLUP);
  pinMode(PIN_BTN2, INPUT_PULLUP);
  for (auto& b : g_btn) { b.debounceMs = BTN_DEBOUNCE_MS; b.longMs = BTN_LONG_MS; }
#endif
  printAccCal();
#if !IS_3ESP
  ble::begin(BLE_NAME);
#endif
  Serial.printf("[BLE] iklan sebagai \"%s\"\n", BLE_NAME);
  Serial.println("[CAL] kalibrasi gyro saat boot: diamkan tangan. Ketik h untuk bantuan.");
}

void loop() {
  uint32_t now = millis();

  bool conn;
  while (ble::popConnChange(conn)) {
    Serial.printf("[BLE] %s\n", conn ? "HP tersambung" : "HP terputus");
    if (!conn) setStreaming(false, "HP terputus");
  }

  ble::Command c;
  while (ble::popCommand(c)) handleCommand(c);

  proto::FramePkt f;
  while (imu::popFrame(f)) {
    if (g_streaming && ble::sendFrame(f)) g_framesSent++;
    if (g_serialStream) printCsv(f);
  }

  uint8_t res, mask;
  while (imu::popCalResult(res, mask)) {
    static const char* txt[] = {"OK", "tangan bergerak", "tidak ada sensor"};
    Serial.printf("[CAL] hasil kalibrasi gyro: %s (sensor 0x%02X)\n", txt[res < 3 ? res : 2], mask);
    imu::printLastCal(Serial);
    uint8_t p[2] = {res, mask};
    ble::sendEvent(proto::EV_GYRO_CAL, g_evSeq++, p, 2);
    if (res == proto::CAL_OK) display::showMessage("Kalibrasi gyro OK", 1500);
  }

#if HAS_BUTTONS
  const int pins[2] = {PIN_BTN1, PIN_BTN2};
  for (uint8_t i = 0; i < 2; i++) {
    BtnEvent e = g_btn[i].update(digitalRead(pins[i]) == LOW, now);
    if (e == BtnEvent::NONE) continue;
    uint8_t p[2] = {(uint8_t)(i + 1), (uint8_t)e};
    ble::sendEvent(proto::EV_BUTTON, g_evSeq++, p, 2);
    display::showButton(i + 1, (uint8_t)e);
    Serial.printf("[BTN] B%u %s\n", i + 1, e == BtnEvent::LONG ? "tahan" : "tekan");
  }
#endif

  audio::service(now);
#if HAS_DFPLAYER
  {   // show the DFPlayer state once on the OLED (so it can be checked on battery, without a PC)
    static uint8_t shown = 0;
    uint16_t files;
    uint8_t st = audio::readyState(files);
    if (st != 0 && st != shown) {
      shown = st;
      char msg[24];
      if (st == 1) snprintf(msg, sizeof(msg), "Audio siap: %u file", files);
      else snprintf(msg, sizeof(msg), "Audio TIDAK menjawab");
      display::showMessage(msg, 6000);
    }
  }
#endif
  uint8_t ast, arsn; uint16_t aid;
  while (audio::popEvent(ast, aid, arsn)) {
    static const char* st[] = {"?", "mulai", "selesai", "GALAT", "dihentikan"};
    Serial.printf("[AUDIO] trek %04u %s %s\n", aid, st[ast < 5 ? ast : 0], audio::reasonText(arsn));
    if (ast == proto::AUD_ERROR) {
      char msg[24];
      snprintf(msg, sizeof(msg), "Audio: %s", audio::reasonText(arsn));
      display::showMessage(msg, 5000);
    }
    uint8_t p[4] = {ast, (uint8_t)aid, (uint8_t)(aid >> 8), arsn};
    ble::sendEvent(proto::EV_AUDIO, g_evSeq++, p, 4);
  }

  if (ble::connected() && now - g_lastStatusMs >= STATUS_INTERVAL_MS) { g_lastStatusMs = now; sendStatus(); }

  if (g_rawStream && now - g_lastRawMs >= 40) { g_lastRawMs = now; printRaw(); }

  display::UiState ui{ble::connected(), g_streaming, imu::calibrating(), imu::biasOk(), audio::playing(),
                      g_timeSet, imu::okMask(), g_timeSet ? localSecondsOfDay() : 0};
  display::service(now, ui);
  updateLed(now);
  handleSerial();
  delay(1);
}
#endif  // !IS_NODE
