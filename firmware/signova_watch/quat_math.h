#pragma once
// Signova watch - quaternion math, Mahony filter, axis remap, gyro-bias stillness detector.
// Pure C++ (no Arduino), so it is unit-tested on the PC (tests/test_watch.cpp).
//
// Conventions (same as signova/rotations.py):
//   Quaternion order (w, x, y, z), Hamilton product.
//   q maps BODY (sensor) -> WORLD:  v_world = q * v_body * q^-1.
//   World frame: Z up (gravity = -Z). Yaw is arbitrary (no magnetometer).
//   Accelerometer reads specific force: at rest it points UP in the body frame (+1 g).
#include <math.h>
#include <stdint.h>

namespace sq {

struct Vec3 {
  float x, y, z;
};
struct Quat {
  float w, x, y, z;
};

inline Vec3 v3(float x, float y, float z) { return Vec3{x, y, z}; }
inline Vec3 add(Vec3 a, Vec3 b) { return v3(a.x + b.x, a.y + b.y, a.z + b.z); }
inline Vec3 sub(Vec3 a, Vec3 b) { return v3(a.x - b.x, a.y - b.y, a.z - b.z); }
inline Vec3 scale(Vec3 a, float s) { return v3(a.x * s, a.y * s, a.z * s); }
inline float dot(Vec3 a, Vec3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
inline Vec3 cross(Vec3 a, Vec3 b) {
  return v3(a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x);
}
inline float norm(Vec3 a) { return sqrtf(dot(a, a)); }

inline Quat qid() { return Quat{1, 0, 0, 0}; }
inline Quat mul(Quat a, Quat b) {
  return Quat{a.w * b.w - a.x * b.x - a.y * b.y - a.z * b.z,
              a.w * b.x + a.x * b.w + a.y * b.z - a.z * b.y,
              a.w * b.y - a.x * b.z + a.y * b.w + a.z * b.x,
              a.w * b.z + a.x * b.y - a.y * b.x + a.z * b.w};
}
inline Quat conj(Quat q) { return Quat{q.w, -q.x, -q.y, -q.z}; }
inline Quat normalize(Quat q) {
  float n = sqrtf(q.w * q.w + q.x * q.x + q.y * q.y + q.z * q.z);
  if (n < 1e-9f) return qid();
  return Quat{q.w / n, q.x / n, q.y / n, q.z / n};
}
inline Quat fromAxisAngle(Vec3 axis, float angle) {
  float n = norm(axis);
  if (n < 1e-9f) return qid();
  float s = sinf(0.5f * angle) / n;
  return Quat{cosf(0.5f * angle), axis.x * s, axis.y * s, axis.z * s};
}
// v_world = q * v * q^-1
inline Vec3 rotate(Quat q, Vec3 v) {
  Vec3 u = v3(q.x, q.y, q.z);
  Vec3 t = scale(cross(u, v), 2.0f);
  return add(add(v, scale(t, q.w)), cross(u, t));
}
// Body-frame "up" direction predicted by q: R^T * (0,0,1).
inline Vec3 upInBody(Quat q) {
  return v3(2.0f * (q.x * q.z - q.w * q.y), 2.0f * (q.w * q.x + q.y * q.z),
            q.w * q.w - q.x * q.x - q.y * q.y + q.z * q.z);
}
// Exact integration of body angular velocity w (rad/s) over dt: q <- q * exp(w dt / 2).
inline Quat integrate(Quat q, Vec3 w, float dt) {
  float a = norm(w) * dt;
  if (a < 1e-9f) return q;
  return normalize(mul(q, fromAxisAngle(w, a)));
}
// Rotation that takes unit-ish vector `from` onto `to` (shortest arc).
inline Quat shortestArc(Vec3 from, Vec3 to) {
  float nf = norm(from), nt = norm(to);
  if (nf < 1e-9f || nt < 1e-9f) return qid();
  Vec3 a = scale(from, 1.0f / nf), b = scale(to, 1.0f / nt);
  float d = dot(a, b);
  if (d < -0.999999f) {   // opposite: any axis perpendicular to a
    Vec3 axis = fabsf(a.x) < 0.9f ? cross(a, v3(1, 0, 0)) : cross(a, v3(0, 1, 0));
    return fromAxisAngle(axis, (float)M_PI);
  }
  Vec3 c = cross(a, b);
  return normalize(Quat{1.0f + d, c.x, c.y, c.z});
}
// Orientation (yaw = arbitrary) whose body "up" equals the measured accel direction.
inline Quat fromGravity(Vec3 acc) {
  if (norm(acc) < 1e-6f) return qid();
  return shortestArc(acc, v3(0, 0, 1));   // body up -> world up
}
// Keep the heading of a predicted orientation but make its tilt match the measured gravity:
// returns q = qPred * d with upInBody(q) = acc direction (used to re-seed a reconnected sensor).
inline Quat alignToGravity(Quat qPred, Vec3 acc) {
  if (norm(acc) < 1e-6f) return qPred;
  return normalize(mul(qPred, shortestArc(acc, upInBody(qPred))));
}
// Re-seed a reconnected sensor whose orientation is known up to a hinge rotation:
//   q(phi) = A * rotY(phi) * B   (finger: A = q_palm * relLast, B = 1; palm: A = q_finger, B = relLast^-1, phi = -bend)
// Fingers bend about their own Y (contract hinge axis), so the bend change while the sensor was offline is
// found from gravity: phi minimises the angle between the predicted and measured "up" (unique unless the
// hinge is vertical; ties prefer phi = 0). The remaining tilt is then removed with alignToGravity.
inline Quat seedHinge(Quat A, Quat B, Vec3 acc) {
  if (norm(acc) < 1e-6f) return normalize(mul(A, B));
  auto cost = [&](float phi) {
    Quat q = mul(mul(A, fromAxisAngle(v3(0, 1, 0), phi)), B);
    Vec3 u = upInBody(q);
    float c = dot(u, acc) / (norm(u) * norm(acc));
    return -c + 1e-4f * fabsf(phi);
  };
  float best = 0, bestC = cost(0);
  for (int k = -36; k <= 36; k++) {   // 5 deg grid
    float phi = k * 5.0f * (float)M_PI / 180.0f, c = cost(phi);
    if (c < bestC) { bestC = c; best = phi; }
  }
  for (float step = 2.5f; step > 0.01f; step *= 0.5f) {   // refine
    float h = step * (float)M_PI / 180.0f;
    float cl = cost(best - h), cr = cost(best + h);
    if (cl < bestC) { bestC = cl; best -= h; }
    else if (cr < bestC) { bestC = cr; best += h; }
  }
  return alignToGravity(mul(mul(A, fromAxisAngle(v3(0, 1, 0), best)), B), acc);
}

// Angle (rad) of the rotation a^-1 * b.
// Normalised linear interpolation (shortest path); accurate for the small steps between 10 ms samples.
inline Quat nlerp(Quat a, Quat b, float t) {
  float d = a.w * b.w + a.x * b.x + a.y * b.y + a.z * b.z;
  float s = d < 0 ? -1.0f : 1.0f;
  return normalize(Quat{a.w + t * (s * b.w - a.w), a.x + t * (s * b.x - a.x), a.y + t * (s * b.y - a.y),
                        a.z + t * (s * b.z - a.z)});
}

inline float angleBetween(Quat a, Quat b) {
  Quat d = mul(conj(a), b);
  float w = fabsf(d.w);
  if (w > 1.0f) w = 1.0f;
  return 2.0f * acosf(w);
}

// ---------------------------------------------------------------- axis remap
// Contract axis i (X along bone, Y = Z x X, Z out of the back of hand/finger) =
// sign * chip axis |code|-1.   Code: +1/-1 = +/-X chip, +2/-2 = +/-Y chip, +3/-3 = +/-Z chip.
struct AxisMap {
  int8_t c[3];
};
inline float pick(const float v[3], int8_t code) {
  int k = (code < 0 ? -code : code) - 1;
  return code < 0 ? -v[k] : v[k];
}
inline Vec3 remap(const AxisMap& m, const float chip[3]) {
  return v3(pick(chip, m.c[0]), pick(chip, m.c[1]), pick(chip, m.c[2]));
}
// Matrix M with v_contract = M v_chip; det must be +1 (a proper rotation), else returns 0/-1.
inline int axisMapDet(const AxisMap& m) {
  float M[3][3] = {};
  for (int i = 0; i < 3; i++) {
    int code = m.c[i];
    int k = (code < 0 ? -code : code) - 1;
    if (k < 0 || k > 2) return 0;
    M[i][k] = code < 0 ? -1.0f : 1.0f;
  }
  float det = M[0][0] * (M[1][1] * M[2][2] - M[1][2] * M[2][1]) -
              M[0][1] * (M[1][0] * M[2][2] - M[1][2] * M[2][0]) +
              M[0][2] * (M[1][0] * M[2][1] - M[1][1] * M[2][0]);
  return (int)lrintf(det);
}
// Quaternion of the frame change: q_contract = q_chip * mapQuat(m)  (used for DMP output).
// mapQuat rotates contract-frame vectors into chip-frame vectors: v_chip = R(mapQuat) v_contract.
inline Quat mapQuat(const AxisMap& m) {
  // Columns of R = chip coordinates of the contract axes = rows of M.
  float R[3][3] = {};
  for (int i = 0; i < 3; i++) {
    int code = m.c[i];
    int k = (code < 0 ? -code : code) - 1;
    R[k][i] = code < 0 ? -1.0f : 1.0f;
  }
  // Rotation matrix -> quaternion (Shepperd).
  float tr = R[0][0] + R[1][1] + R[2][2];
  Quat q;
  if (tr > 0) {
    float s = sqrtf(tr + 1.0f) * 2.0f;
    q = Quat{0.25f * s, (R[2][1] - R[1][2]) / s, (R[0][2] - R[2][0]) / s, (R[1][0] - R[0][1]) / s};
  } else if (R[0][0] > R[1][1] && R[0][0] > R[2][2]) {
    float s = sqrtf(1.0f + R[0][0] - R[1][1] - R[2][2]) * 2.0f;
    q = Quat{(R[2][1] - R[1][2]) / s, 0.25f * s, (R[0][1] + R[1][0]) / s, (R[0][2] + R[2][0]) / s};
  } else if (R[1][1] > R[2][2]) {
    float s = sqrtf(1.0f + R[1][1] - R[0][0] - R[2][2]) * 2.0f;
    q = Quat{(R[0][2] - R[2][0]) / s, (R[0][1] + R[1][0]) / s, 0.25f * s, (R[1][2] + R[2][1]) / s};
  } else {
    float s = sqrtf(1.0f + R[2][2] - R[0][0] - R[1][1]) * 2.0f;
    q = Quat{(R[1][0] - R[0][1]) / s, (R[0][2] + R[2][0]) / s, (R[1][2] + R[2][1]) / s, 0.25f * s};
  }
  return normalize(q);
}

// ---------------------------------------------------------------- Mahony
struct MahonyParams {
  float kp = 0.3f;          // accel correction gain (1/s); 0.3 = best tilt under ~3 m/s^2 hand accel (host sim)
  float kpStart = 5.0f;     // fast convergence right after (re)initialisation ...
  float startTime = 2.0f;   // ... for this many seconds
  float ki = 0.0f;          // integral (bias) gain; 0 = off (bias handled by stillness detector)
  float accGate = 0.15f;    // use accel only if | |a|/g - 1 | < accGate
  float g = 9.80665f;
};

class Mahony {
 public:
  MahonyParams p;
  Quat q = {1, 0, 0, 0};
  Vec3 integral = {0, 0, 0};
  bool initialized = false;
  bool lastAccUsed = false;
  float sinceInit = 0;

  void reset() { initialized = false; integral = v3(0, 0, 0); q = qid(); sinceInit = 0; }
  void seed(Quat q0) { q = normalize(q0); initialized = true; sinceInit = 0; integral = v3(0, 0, 0); }

  // gyro in rad/s (bias already removed), acc in m/s^2, both in the contract body frame.
  void update(Vec3 gyro, Vec3 acc, float dt) {
    float an = norm(acc);
    if (!initialized) {
      if (an > 0.5f * p.g) { q = fromGravity(acc); initialized = true; sinceInit = 0; }
      return;
    }
    sinceInit += dt;
    float kp = sinceInit < p.startTime ? p.kpStart : p.kp;
    Vec3 w = gyro;
    lastAccUsed = an > 1e-6f && fabsf(an / p.g - 1.0f) < p.accGate;
    if (lastAccUsed) {
      Vec3 e = cross(scale(acc, 1.0f / an), upInBody(q));   // measured x predicted
      if (p.ki > 0) integral = add(integral, scale(e, p.ki * dt));
      w = add(add(w, scale(e, kp)), integral);
    }
    q = integrate(q, w, dt);
  }
};

// ---------------------------------------------------------------- stillness / gyro bias
// Stillness over a window of `expected` samples, tolerant to the physiological tremor of a hand that wears
// the glove (measured on the real glove: 0.4-1.1 deg/s std, short peaks of several deg/s). "Still" when
//   - gyro std per axis < stdMax          (tremor is zero-mean: it does not bias the mean)
//   - gyro mean of 1st and 2nd half differ < halfDiffMax per axis   (no slow, steady rotation)
//   - gravity direction of the two halves differs < accAngleMax     (no slow tilting, which a gyro bias
//                                                                    estimate could not tell from bias)
//   - |acc| varies < accTol * g        (no bumps; the VARIATION is used because cheap MPU6050
//                                       accelerometers are several % off in scale)
struct StillWindow {
  int n = 0, half = 0;
  Vec3 sum = {0, 0, 0}, sumSq = {0, 0, 0}, sumFirst = {0, 0, 0};
  Vec3 accFirst = {0, 0, 0}, accSecond = {0, 0, 0};
  float accMin = 0, accMax = 0, accTolAbs = 0;

  void clear(int expected = 100) {
    n = 0; half = expected / 2;
    sum = sumSq = sumFirst = accFirst = accSecond = v3(0, 0, 0);
  }
  void add(Vec3 gyroRaw, Vec3 acc, float accTol, float g) {
    float an = norm(acc);
    if (n == 0) { accMin = an; accMax = an; }
    accMin = fminf(accMin, an);
    accMax = fmaxf(accMax, an);
    accTolAbs = accTol * g;
    sum = sq::add(sum, gyroRaw);
    sumSq = sq::add(sumSq, v3(gyroRaw.x * gyroRaw.x, gyroRaw.y * gyroRaw.y, gyroRaw.z * gyroRaw.z));
    if (n < half) { sumFirst = sq::add(sumFirst, gyroRaw); accFirst = sq::add(accFirst, acc); }
    else accSecond = sq::add(accSecond, acc);
    n++;
  }
  Vec3 mean() const { return n ? scale(sum, 1.0f / n) : v3(0, 0, 0); }
  float maxStd() const {
    if (n < 2) return 1e9f;
    Vec3 m = mean();
    float vx = sumSq.x / n - m.x * m.x, vy = sumSq.y / n - m.y * m.y, vz = sumSq.z / n - m.z * m.z;
    return sqrtf(fmaxf(0.0f, fmaxf(vx, fmaxf(vy, vz))));
  }
  float halfDiff() const {
    if (half <= 0 || n <= half) return 1e9f;
    Vec3 a = scale(sumFirst, 1.0f / half), b = scale(sub(sum, sumFirst), 1.0f / (n - half));
    Vec3 d = sub(a, b);
    return fmaxf(fabsf(d.x), fmaxf(fabsf(d.y), fabsf(d.z)));
  }
  float accAngle() const {
    if (n <= half) return 1e9f;
    float c = dot(accFirst, accSecond) / (norm(accFirst) * norm(accSecond) + 1e-12f);
    return acosf(fminf(1.0f, c));
  }
  bool still(float stdMax, float halfDiffMax, float accAngleMax) const {
    return n > half && accMax - accMin < accTolAbs && maxStd() < stdMax && halfDiff() < halfDiffMax &&
           accAngle() < accAngleMax;
  }
};

// int16 quaternion component, scale 1/16384 (same as MPU6050 DMP convention).
inline int16_t qToI16(float v) {
  float s = v * 16384.0f;
  if (s > 32767.0f) s = 32767.0f;
  if (s < -32768.0f) s = -32768.0f;
  return (int16_t)lrintf(s);
}
inline int16_t toI16(float v, float unitsPerOne) {
  float s = v * unitsPerOne;
  if (s > 32767.0f) s = 32767.0f;
  if (s < -32768.0f) s = -32768.0f;
  return (int16_t)lrintf(s);
}

}  // namespace sq
