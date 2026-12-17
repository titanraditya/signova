// Host unit tests for the pure parts of the Signova watch firmware.
// Run: firmware/signova_watch/tests/run_host_tests.sh
#include <cstdio>
#include <cmath>
#include <cstdlib>
#include <random>
#include "../quat_math.h"
#include "../protocol.h"
#include "../button_logic.h"
#include "../dfplayer_frame.h"
#include "../node_proto.h"

using namespace sq;

static int g_fail = 0, g_pass = 0;
#define CHECK(cond, ...)                                              \
  do {                                                                \
    if (cond) { g_pass++; }                                           \
    else { g_fail++; printf("FAIL %s:%d: ", __FILE__, __LINE__);      \
           printf(__VA_ARGS__); printf("\n"); }                       \
  } while (0)

static const float DEG = (float)M_PI / 180.0f;
static const float G = 9.80665f;

static float vecAngle(Vec3 a, Vec3 b) {
  float c = dot(a, b) / (norm(a) * norm(b));
  if (c > 1) c = 1;
  if (c < -1) c = -1;
  return acosf(c);
}
// Body angular velocity that takes q0 to q1 in time h (exact for constant rate).
static Vec3 bodyRate(Quat q0, Quat q1, float h) {
  Quat d = mul(conj(q0), q1);
  if (d.w < 0) d = Quat{-d.w, -d.x, -d.y, -d.z};
  float s = sqrtf(d.x * d.x + d.y * d.y + d.z * d.z);
  if (s < 1e-12f) return v3(0, 0, 0);
  float ang = 2.0f * atan2f(s, d.w);
  return scale(v3(d.x, d.y, d.z), ang / (s * h));
}

static void testQuatBasics() {
  Quat q = fromAxisAngle(v3(0, 0, 1), 90 * DEG);
  Vec3 r = rotate(q, v3(1, 0, 0));
  CHECK(fabsf(r.x) < 1e-6f && fabsf(r.y - 1) < 1e-6f, "90 deg about Z maps X->Y (got %f %f %f)", r.x, r.y, r.z);
  Quat a = fromAxisAngle(v3(1, 2, 3), 0.7f), b = fromAxisAngle(v3(-1, 0.5f, 2), 1.1f);
  Vec3 v = v3(0.3f, -0.2f, 0.9f);
  Vec3 lhs = rotate(mul(a, b), v), rhs = rotate(a, rotate(b, v));
  CHECK(norm(sub(lhs, rhs)) < 1e-5f, "rotate(a*b) == rotate(a, rotate(b))");
  // upInBody == R^T ez
  Vec3 up = upInBody(a), ref = rotate(conj(a), v3(0, 0, 1));
  CHECK(norm(sub(up, ref)) < 1e-5f, "upInBody matches R^T ez");
  // integrate: constant rate about body X for 1 s at 100 Hz == 0.5 rad rotation
  Quat qi = qid();
  for (int i = 0; i < 100; i++) qi = integrate(qi, v3(0.5f, 0, 0), 0.01f);
  CHECK(angleBetween(qi, fromAxisAngle(v3(1, 0, 0), 0.5f)) < 1e-4f, "gyro integration exact");
  // body-frame integration: rotate about body Z after tilting 90 deg about X
  Quat t = fromAxisAngle(v3(1, 0, 0), 90 * DEG);
  Quat t2 = integrate(t, v3(0, 0, 1.0f), 0.3f);
  CHECK(angleBetween(t2, mul(t, fromAxisAngle(v3(0, 0, 1), 0.3f))) < 1e-5f, "integration is in the body frame");
}

static void testFromGravity() {
  std::mt19937 rng(1);
  std::uniform_real_distribution<float> u(-1, 1);
  float worst = 0;
  for (int i = 0; i < 500; i++) {
    Quat q = normalize(Quat{u(rng), u(rng), u(rng), u(rng)});
    Vec3 acc = scale(upInBody(q), G);
    Quat e = fromGravity(acc);
    float err = vecAngle(upInBody(e), upInBody(q));
    if (err > worst) worst = err;
  }
  CHECK(worst < 0.05f * DEG, "fromGravity reproduces tilt (worst %.4f deg)", worst / DEG);
  Quat up = fromGravity(v3(0, 0, -G));
  CHECK(vecAngle(upInBody(up), v3(0, 0, -1)) < 1e-3f, "fromGravity upside down");
  Quat flat = fromGravity(v3(0, 0, G));
  CHECK(angleBetween(flat, qid()) < 1e-6f, "flat sensor -> identity");
}

static void testAlignToGravity() {
  std::mt19937 rng(3);
  std::uniform_real_distribution<float> u(-1, 1);
  float worstUp = 0, worstQ = 0;
  for (int i = 0; i < 300; i++) {
    Quat truth = normalize(Quat{u(rng), u(rng), u(rng), u(rng)});
    // prediction = truth with a tilt error of up to ~15 deg about a horizontal WORLD axis
    Quat pred = mul(fromAxisAngle(v3(u(rng), u(rng), 0.0f), 0.25f * u(rng)), truth);
    Vec3 acc = scale(upInBody(truth), G);
    Quat q = alignToGravity(pred, acc);
    worstUp = fmaxf(worstUp, vecAngle(upInBody(q), upInBody(truth)));
    worstQ = fmaxf(worstQ, angleBetween(q, truth));
  }
  CHECK(worstUp < 0.05f * DEG, "alignToGravity: tilt equals measured gravity (%.3f deg)", worstUp / DEG);
  CHECK(worstQ < 0.2f * DEG, "alignToGravity: heading kept from prediction (worst %.2f deg)", worstQ / DEG);
}

static void testSeedHinge() {
  std::mt19937 rng(5);
  std::uniform_real_distribution<float> u(-1, 1);
  float worstF = 0, worstP = 0;
  int used = 0;
  for (int i = 0; i < 400; i++) {
    Quat palm = normalize(Quat{u(rng), u(rng), u(rng), u(rng)});
    Quat relOld = fromAxisAngle(v3(0, 1, 0), 0.8f * u(rng));
    Quat relNew = mul(relOld, fromAxisAngle(v3(0, 1, 0), 1.2f * u(rng)));   // bent up to ~70 deg more while offline
    Quat finger = mul(palm, relNew);
    Vec3 hingeW = rotate(finger, v3(0, 1, 0));
    if (fabsf(hingeW.z) > 0.9f) continue;   // hinge nearly vertical: bend not observable from gravity
    used++;
    Quat fs = seedHinge(mul(palm, relOld), qid(), scale(upInBody(finger), G));          // finger reconnects
    Quat ps = seedHinge(finger, conj(relOld), scale(upInBody(palm), G));               // palm reconnects
    worstF = fmaxf(worstF, angleBetween(fs, finger));
    worstP = fmaxf(worstP, angleBetween(ps, palm));
  }
  CHECK(used > 300 && worstF < 0.5f * DEG, "seedHinge: reconnected finger recovers bend + heading (worst %.3f deg, %d cases)", worstF / DEG, used);
  CHECK(worstP < 0.5f * DEG, "seedHinge: reconnected palm recovered from a finger (worst %.3f deg)", worstP / DEG);
}

static void testAxisMap() {
  AxisMap id{{1, 2, 3}};
  CHECK(axisMapDet(id) == 1, "identity map det +1");
  AxisMap mirror{{1, -2, 3}};
  CHECK(axisMapDet(mirror) == -1, "mirror map rejected (det -1)");
  AxisMap bad{{1, 1, 3}};
  CHECK(axisMapDet(bad) == 0, "degenerate map rejected");
  // All 24 proper maps: vector remap agrees with quaternion composition q_contract = q_chip * mapQuat.
  int codes[6] = {1, -1, 2, -2, 3, -3};
  int proper = 0;
  Quat qchip = fromAxisAngle(v3(0.3f, -0.8f, 0.5f), 1.2f);
  for (int a = 0; a < 6; a++) for (int b = 0; b < 6; b++) for (int c = 0; c < 6; c++) {
    AxisMap m{{(int8_t)codes[a], (int8_t)codes[b], (int8_t)codes[c]}};
    if (axisMapDet(m) != 1) continue;
    proper++;
    Quat qm = mapQuat(m);
    // A world vector seen in chip frame, remapped, must equal the same vector seen in contract frame.
    Vec3 w = v3(0.2f, 0.7f, -0.4f);
    Vec3 vc = rotate(conj(qchip), w);
    float chip[3] = {vc.x, vc.y, vc.z};
    Vec3 viaMap = remap(m, chip);
    Vec3 viaQuat = rotate(conj(mul(qchip, qm)), w);
    CHECK(norm(sub(viaMap, viaQuat)) < 1e-5f, "map %d,%d,%d: vector remap == quaternion remap", codes[a], codes[b], codes[c]);
  }
  CHECK(proper == 24, "24 proper axis maps (got %d)", proper);
}

// Simulated hand motion: rotations up to ~70 deg, linear accel ~3 m/s^2, gyro noise + small bias.
struct SimResult { float tiltMax, tiltRms, relMax; };
static SimResult simulate(float kp, float biasRad, float linAmp, unsigned seed) {
  std::mt19937 rng(seed);
  std::normal_distribution<float> gn(0.0f, 0.003f);   // gyro noise rad/s (MPU6050 ~0.05 deg/s/rtHz)
  std::normal_distribution<float> an(0.0f, 0.05f);    // accel noise m/s^2
  // Hand still for the first 3 s (as at power-on / gyro calibration), then moving.
  auto truthPalm = [](float t) {
    t = t < 3.0f ? 0.0f : t - 3.0f;
    Quat a = fromAxisAngle(v3(0, 0, 1), 0.8f * sinf(0.7f * t));
    Quat b = fromAxisAngle(v3(0, 1, 0), 0.9f * sinf(1.3f * t + 0.4f));
    Quat c = fromAxisAngle(v3(1, 0, 0), 0.6f * sinf(2.1f * t + 1.0f));
    return mul(mul(a, b), c);
  };
  auto truthFinger = [&](float t) {   // finger bends 0..90 deg about its Y (hinge) relative to the palm
    float tf = t < 3.0f ? 0.0f : t - 3.0f;
    return mul(truthPalm(t), fromAxisAngle(v3(0, 1, 0), 0.8f * (1 - cosf(1.7f * tf))));
  };
  auto linAcc = [&](float t) { if (t < 3.0f) return v3(0, 0, 0); t -= 3.0f; return v3(linAmp * sinf(2.3f * t), linAmp * cosf(1.9f * t), 0.5f * linAmp * sinf(3.1f * t)); };

  Mahony fp, ff;
  fp.p.kp = kp; ff.p.kp = kp;
  const float dt = 0.01f;
  float tiltMax = 0, tiltSum = 0; int nT = 0;
  float relMax = 0;
  Quat calP{}, calF{}, calTP{}, calTF{};
  for (int i = 0; i <= 3000; i++) {   // 30 s
    float t = i * dt;
    Quat qp = truthPalm(t), qf = truthFinger(t);
    Vec3 wp = i ? bodyRate(truthPalm(t - dt), qp, dt) : v3(0, 0, 0);
    Vec3 wf = i ? bodyRate(truthFinger(t - dt), qf, dt) : v3(0, 0, 0);
    Vec3 la = linAcc(t);
    Vec3 ap = rotate(conj(qp), add(v3(0, 0, G), la));
    Vec3 af = rotate(conj(qf), add(v3(0, 0, G), la));
    Vec3 noiseP = v3(gn(rng), gn(rng), gn(rng)), noiseF = v3(gn(rng), gn(rng), gn(rng));
    fp.update(add(add(wp, noiseP), v3(biasRad, -biasRad, biasRad)), add(ap, v3(an(rng), an(rng), an(rng))), dt);
    ff.update(add(wf, noiseF), add(af, v3(an(rng), an(rng), an(rng))), dt);
    if (t >= 5.0f) {
      float e = vecAngle(upInBody(fp.q), upInBody(qp));
      tiltMax = fmaxf(tiltMax, e); tiltSum += e * e; nT++;
    }
    // Pose calibration at t = 5 s (like the glove session start), then compare calibrated q_rel.
    if (i == 500) { calP = fp.q; calF = ff.q; calTP = qp; calTF = qf; }
    if (i > 500) {
      Quat relEst = mul(conj(mul(conj(calP), calF)), mul(conj(fp.q), ff.q));
      Quat relTru = mul(conj(mul(conj(calTP), calTF)), mul(conj(qp), qf));
      relMax = fmaxf(relMax, angleBetween(relEst, relTru));
    }
  }
  return SimResult{tiltMax / DEG, sqrtf(tiltSum / nT) / DEG, relMax / DEG};
}

static void testMahonyStaticConvergence() {
  Mahony f;
  f.update(v3(0, 0, 0), v3(0, 0, G), 0.01f);   // init flat
  f.q = fromAxisAngle(v3(1, 0, 0), 25 * DEG);  // inject a 25 deg tilt error
  Quat truth = fromAxisAngle(v3(0, 1, 0), 10 * DEG);
  Vec3 acc = rotate(conj(truth), v3(0, 0, G));
  for (int i = 0; i < 500; i++) f.update(v3(0, 0, 0), acc, 0.01f);   // 5 s
  float e = vecAngle(upInBody(f.q), upInBody(truth));
  CHECK(e < 1.0f * DEG, "static tilt error converges below 1 deg in 5 s (got %.3f deg)", e / DEG);
}

static void testMahonyGate() {
  Mahony f;
  f.update(v3(0, 0, 0), v3(0, 0, G), 0.01f);
  Quat before = f.q;
  f.update(v3(0, 0, 0), v3(15, 0, G), 0.01f);   // |a| = 1.84 g -> ignored
  CHECK(!f.lastAccUsed && angleBetween(before, f.q) < 1e-6f, "large linear acceleration is gated out");
}

static void testMahonyMotion() {
  SimResult r = simulate(0.3f, 0.0f, 3.0f, 7);
  printf("  sim kp=0.3, no bias, lin 3 m/s^2 : tilt max %.2f rms %.2f deg, calibrated q_rel max err %.2f deg\n", r.tiltMax, r.tiltRms, r.relMax);
  CHECK(r.tiltMax < 8.0f && r.tiltRms < 3.5f, "tilt bounded under continuous 3 m/s^2 hand acceleration");
  CHECK(r.relMax < 6.0f, "calibrated finger q_rel error small (%.2f deg)", r.relMax);
  SimResult b = simulate(0.3f, 0.01f, 3.0f, 8);
  printf("  sim kp=0.3, palm bias 0.01 rad/s: tilt max %.2f rms %.2f deg, q_rel max err %.2f deg (yaw drift, not correctable)\n", b.tiltMax, b.tiltRms, b.relMax);
  CHECK(b.tiltMax < 8.0f, "uncorrected gyro bias of 0.6 deg/s: tilt still bounded");
  SimResult q = simulate(0.3f, 0.0f, 1.5f, 9);
  printf("  sim kp=0.3, lin 1.5 m/s^2      : tilt max %.2f rms %.2f deg\n", q.tiltMax, q.tiltRms);
  CHECK(q.tiltMax < 4.0f && q.tiltRms < 2.0f, "moderate motion: tilt within 4 deg");
}

static void testStillWindow() {
  const float D = DEG;                         // deg -> rad
  const float STD = 2.0f * D, HALF = 0.6f * D, ANG = 1.0f * D;
  const int N = 200;                           // 2 s at 100 Hz
  std::mt19937 rng(11);
  std::normal_distribution<float> gn(0.0f, 0.8f * D), an(0.0f, 0.03f);
  Vec3 bias = v3(0.02f, -0.01f, 0.03f);
  // 1) hand wearing the glove: tremor (8-10 Hz, ~1.5 deg/s) + noise + bias -> still, mean = bias
  StillWindow t; t.clear(N);
  for (int i = 0; i < N; i++) {
    float tt = i * 0.01f;
    Vec3 tremor = v3(1.5f * D * sinf(2 * (float)M_PI * 9 * tt), 1.0f * D * sinf(2 * (float)M_PI * 8 * tt + 1), 0.8f * D * sinf(2 * (float)M_PI * 10 * tt));
    t.add(add(add(bias, tremor), v3(gn(rng), gn(rng), gn(rng))), v3(an(rng), an(rng), G + an(rng)), 0.05f, G);
  }
  CHECK(t.still(STD, HALF, ANG), "hand tremor counts as still (std %.2f half %.2f deg/s)", t.maxStd() / D, t.halfDiff() / D);
  CHECK(norm(sub(t.mean(), bias)) < 0.25f * D, "bias from tremor window within 0.25 deg/s (%.3f)", norm(sub(t.mean(), bias)) / D);
  // 2) slow steady tilt 1.5 deg/s (looks like a bias to the gyro) -> rejected by the gravity direction
  StillWindow tilt; tilt.clear(N);
  for (int i = 0; i < N; i++) {
    float ang = 1.5f * D * i * 0.01f;
    tilt.add(add(bias, v3(1.5f * D, 0, 0)), rotate(conj(fromAxisAngle(v3(1, 0, 0), ang)), v3(0, 0, G)), 0.05f, G);
  }
  CHECK(!tilt.still(STD, HALF, ANG), "slow steady tilt rejected (gravity moved %.2f deg)", tilt.accAngle() / D);
  // 3) slow rotation about the vertical speeding up 0 -> 2 deg/s -> rejected by the half-window means
  StillWindow yaw; yaw.clear(N);
  for (int i = 0; i < N; i++) yaw.add(add(bias, v3(0, 0, 2.0f * D * i / N)), v3(0, 0, G), 0.05f, G);
  CHECK(!yaw.still(STD, HALF, ANG), "accelerating slow yaw rejected (half diff %.2f deg/s)", yaw.halfDiff() / D);
  // 4) a gesture (30 deg/s) -> rejected by the std
  StillWindow m; m.clear(N);
  for (int i = 0; i < N; i++) m.add(v3(30 * D * sinf(i * 0.1f), 0, 0), v3(0, 0, G), 0.05f, G);
  CHECK(!m.still(STD, HALF, ANG), "gesture rejected");
  // 5) a bump on the table -> rejected by |a|
  StillWindow bump; bump.clear(N);
  for (int i = 0; i < N; i++) bump.add(bias, v3(0, 0, i == 50 ? 13.0f : G), 0.05f, G);
  CHECK(!bump.still(STD, HALF, ANG), "accel bump rejected");
  // 6) accelerometer 8.6 % high (real MPU6050) but steady -> still
  StillWindow off; off.clear(N);
  for (int i = 0; i < N; i++) off.add(bias, v3(-6.96f, -4.58f, -6.64f + 0.01f * (i % 3)), 0.05f, G);
  CHECK(off.still(STD, HALF, ANG), "steady but mis-scaled accelerometer still counts as still");
  // 7) a window that has not reached its second half is never "still"
  StillWindow early; early.clear(N);
  for (int i = 0; i < N / 2; i++) early.add(bias, v3(0, 0, G), 0.05f, G);
  CHECK(!early.still(STD, HALF, ANG), "incomplete window not still");
}

static void testProtocol() {
  proto::FramePkt p{};
  p.type = proto::PKT_FRAME;
  p.seq = 0x1234;
  p.q[0][0] = qToI16(1.0f);
  p.q[5][3] = qToI16(-0.70710678f);
  p.gyro[2] = toI16(-3.5f, proto::GYRO_UNITS);
  p.acc[0] = toI16(78.4f, proto::ACC_UNITS);
  const uint8_t* b = reinterpret_cast<const uint8_t*>(&p);
  CHECK(b[0] == 0x10 && b[2] == 0x34 && b[3] == 0x12, "header little-endian");
  CHECK(p.q[0][0] == 16384 && p.q[5][3] == -11585, "quat scale 1/16384");
  CHECK(p.gyro[2] == -1750 && p.acc[0] == 7840, "gyro/acc units");
  CHECK(offsetof(proto::FramePkt, q) == 8 && offsetof(proto::FramePkt, gyro) == 56 &&
        offsetof(proto::FramePkt, acc) == 62 && offsetof(proto::FramePkt, ok_mask) == 68, "frame offsets");
  CHECK(toI16(1000.0f, proto::ACC_UNITS) == 32767, "saturation");
  CHECK(proto::MIN_MTU == 73, "min MTU 73");
}

static void testButtons() {
  ButtonLogic b;
  uint32_t t = 0;
  int shorts = 0, longs = 0;
  auto run = [&](bool level, uint32_t ms) {
    for (uint32_t i = 0; i < ms; i++, t++) {
      BtnEvent e = b.update(level, t);
      if (e == BtnEvent::SHORT) shorts++;
      if (e == BtnEvent::LONG) longs++;
    }
  };
  // bouncy short press
  run(true, 3); run(false, 2); run(true, 4); run(false, 1); run(true, 200); run(false, 100);
  CHECK(shorts == 1 && longs == 0, "bouncy short press -> 1 SHORT (got %d/%d)", shorts, longs);
  // long press: LONG fires while held, no SHORT on release
  run(true, 1500);
  CHECK(longs == 1, "LONG fires while still held");
  run(false, 100);
  CHECK(shorts == 1 && longs == 1, "no SHORT after LONG");
  // glitch shorter than debounce is ignored
  run(true, 10); run(false, 100);
  CHECK(shorts == 1, "10 ms glitch ignored");
}

static void testDfplayer() {
  uint8_t f[10];
  dfp::build(f, dfp::CMD_PLAY_MP3, 1);
  const uint8_t ref[10] = {0x7E, 0xFF, 0x06, 0x12, 0x00, 0x00, 0x01, 0xFE, 0xE8, 0xEF};
  bool same = true;
  for (int i = 0; i < 10; i++) same &= f[i] == ref[i];
  CHECK(same, "play /MP3/0001 frame matches datasheet example");
  dfp::Parser p;
  uint8_t fin[10];
  dfp::build(fin, dfp::EV_TF_FINISHED, 7);
  bool got = false;
  p.feed(0x00);   // junk before frame
  for (int i = 0; i < 10; i++) got = p.feed(fin[i]);
  CHECK(got && p.cmd == dfp::EV_TF_FINISHED && p.param == 7, "parser decodes finished event");
  fin[8] ^= 1;
  got = false;
  for (int i = 0; i < 10; i++) got = p.feed(fin[i]);
  CHECK(!got, "bad checksum rejected");
}

static void testNodeProto() {
  using namespace nproto;
  NodePkt p{};
  p.type = PKT_NODE; p.version = VERSION; p.node_id = 1; p.seq = 0xBEEF; p.t_us = 0x01020304;
  setValid(p.valid, 0, 0); setValid(p.valid, 1, 1);
  p.raw[1][1][5] = -1234;
  const uint8_t* b = reinterpret_cast<const uint8_t*>(&p);
  CHECK(sizeof(NodePkt) == 60 && NODE_MIN_MTU == 63, "node packet 60 B, MTU 63");
  CHECK(offsetof(NodePkt, seq) == 4 && offsetof(NodePkt, t_us) == 8 && offsetof(NodePkt, raw) == 12, "node offsets");
  CHECK(b[4] == 0xEF && b[5] == 0xBE, "seq little-endian");
  CHECK(p.valid == 0x09 && validBit(p.valid, 0, 0) && !validBit(p.valid, 0, 1) && !validBit(p.valid, 1, 0) &&
        validBit(p.valid, 1, 1), "valid bits = sample*2 + sensor");
  CHECK(b[12 + (1 * 2 + 1) * 12 + 10] == 0x2E && b[12 + (1 * 2 + 1) * 12 + 11] == 0xFB, "raw[1][1][5] position");
  NodePkt q;
  CHECK(parse(b, sizeof(p), q) && q.raw[1][1][5] == -1234 && q.node_id == 1, "parse round trip");
  CHECK(!parse(b, sizeof(p) - 1, q), "wrong size rejected");
  uint8_t bad[sizeof(NodePkt)];
  memcpy(bad, b, sizeof(bad)); bad[1] = 2;
  CHECK(!parse(bad, sizeof(bad), q), "wrong version rejected");
  memcpy(bad, b, sizeof(bad)); bad[2] = 2;
  CHECK(!parse(bad, sizeof(bad), q), "node id > 1 rejected");
  SeqTracker t;
  CHECK(t.gap(100) == 0 && t.gap(101) == 0, "continuous");
  CHECK(t.gap(104) == 4 && t.lost == 4, "2 packets lost = 4 samples");
  CHECK(t.gap(65535) == 0, "big jump backwards = restart, not loss");
  CHECK(t.gap(0) == 0 && t.gap(2) == 2, "wrap 65535 -> 0 continuous, then 1 lost");
  t.reset();
  CHECK(t.gap(7) == 0 && t.lost == 6, "after reset (new connection) no false loss");
}

int main() {
  testQuatBasics();
  testFromGravity();
  testAlignToGravity();
  testSeedHinge();
  testAxisMap();
  testMahonyStaticConvergence();
  testMahonyGate();
  testMahonyMotion();
  testStillWindow();
  testProtocol();
  testButtons();
  testDfplayer();
  testNodeProto();
  printf("%d passed, %d failed\n", g_pass, g_fail);
  return g_fail ? 1 : 0;
}
