/// Signova watch BLE protocol v1 (port of `signova/watch.py`; byte layout: firmware/signova_watch/protocol.h,
/// README §6). Pure Dart, no Bluetooth: the transport lives in `ble.dart`.
library;

import 'dart:convert';
import 'dart:typed_data';

const svcUuid = '53494e4f-5641-4f00-8000-000000000100';
const cmdUuid = '53494e4f-5641-4f00-8000-000000000101';
const frameUuid = '53494e4f-5641-4f00-8000-000000000102';
const eventUuid = '53494e4f-5641-4f00-8000-000000000103';

enum WatchSide { left, right }

/// Advertised names (scan response); the side is confirmed by HELLO.
const watchNames = {WatchSide.right: 'Signova-R', WatchSide.left: 'Signova-L'};

WatchSide? sideFromName(String name) => switch (name) {
  'Signova-R' => WatchSide.right,
  'Signova-L' => WatchSide.left,
  _ => null,
};

// commands (phone -> watch): [cmd][seq][payload]
const cmdHello = 0x01, cmdPing = 0x02, cmdGetStatus = 0x03, cmdStreamStart = 0x04, cmdStreamStop = 0x05;
const cmdGyroCal = 0x06, cmdSetTime = 0x07;
const cmdDisplayText = 0x20, cmdPlay = 0x30, cmdAudioStop = 0x31, cmdSetVolume = 0x32;

// events (watch -> phone): [type][seq][payload]
const evAck = 0x81, evStatus = 0x82, evButton = 0x83, evAudio = 0x84, evHello = 0x85, evPong = 0x86, evGyroCal = 0x87;

const ackText = {
  0: 'OK',
  1: 'parameter salah',
  2: 'state salah',
  3: 'tidak didukung',
  4: 'MTU kurang',
  5: 'perintah tak dikenal',
  6: 'antrean penuh',
  7: 'belum subscribe',
};

const audioReasonText = {
  1: 'DFPlayer sibuk',
  2: 'DFPlayer tidur',
  3: 'galat serial',
  4: 'galat checksum',
  5: 'trek di luar jumlah file',
  6: 'file tidak ada di kartu SD',
  7: 'galat sisip',
  8: 'kartu SD gagal dibaca',
  9: 'DFPlayer tidur',
  20: 'DFPlayer tidak menjawab (daya/kabel)',
  21: 'tidak mulai memutar',
  22: 'batas waktu',
};

const ffGyroBiasOk = 0x01, ffFusionDmp = 0x02, ffCalibrating = 0x04, ffSensorReset = 0x08;
const capButtons = 1, capOled = 2, capDfplayer = 4;

/// Level at which the app shows the battery as low.
const batteryLowPercent = 15;
const quatUnits = 16384.0, gyroUnits = 500.0, accUnits = 100.0;
const gravity = 9.80665;
const pktFrame = 0x10;
const frameSize = 70;
const minMtu = frameSize + 3;
const maxText = 120;
const maxPlayIds = 16;

/// One FramePkt: absolute quaternions (contract axes, body -> world, arbitrary yaw per sensor).
class WatchFrame {
  WatchFrame({
    required this.seq,
    required this.tUs,
    required this.flags,
    required this.q,
    required this.gyro,
    required this.acc,
    required this.okMask,
  });

  final int seq;
  final int tUs;
  final int flags;

  /// 6 x (w, x, y, z): palm, thumb, index, middle, ring, pinky; zeros where invalid.
  final Float64List q;

  /// rad/s, palm sensor frame, bias removed.
  final Float64List gyro;

  /// m/s^2 including gravity, palm sensor frame.
  final Float64List acc;
  final int okMask;

  bool ok(int i) => (okMask >> i) & 1 == 1;
  bool get complete => okMask & 0x3F == 0x3F;
}

WatchFrame decodeFrame(Uint8List data) {
  if (data.length != frameSize || data[0] != pktFrame) {
    throw FormatException('bukan FramePkt (${data.length} B)');
  }
  final b = ByteData.sublistView(data);
  final q = Float64List(24);
  for (var i = 0; i < 24; i++) {
    q[i] = b.getInt16(8 + 2 * i, Endian.little) / quatUnits;
  }
  final gyro = Float64List(3), acc = Float64List(3);
  for (var i = 0; i < 3; i++) {
    gyro[i] = b.getInt16(56 + 2 * i, Endian.little) / gyroUnits;
    acc[i] = b.getInt16(62 + 2 * i, Endian.little) / accUnits;
  }
  return WatchFrame(
    seq: b.getUint16(2, Endian.little),
    tUs: b.getUint32(4, Endian.little),
    flags: data[1],
    q: q,
    gyro: gyro,
    acc: acc,
    okMask: data[68],
  );
}

/// FramePkt bytes (tests, fake watch).
Uint8List encodeFrame(WatchFrame f) {
  final out = Uint8List(frameSize);
  final b = ByteData.sublistView(out);
  int i16(double v, double units) => (v * units).round().clamp(-32768, 32767);
  out[0] = pktFrame;
  out[1] = f.flags;
  b.setUint16(2, f.seq & 0xFFFF, Endian.little);
  b.setUint32(4, f.tUs & 0xFFFFFFFF, Endian.little);
  for (var i = 0; i < 24; i++) {
    b.setInt16(8 + 2 * i, i16(f.q[i], quatUnits), Endian.little);
  }
  for (var i = 0; i < 3; i++) {
    b.setInt16(56 + 2 * i, i16(f.gyro[i], gyroUnits), Endian.little);
    b.setInt16(62 + 2 * i, i16(f.acc[i], accUnits), Endian.little);
  }
  out[68] = f.okMask;
  return out;
}

Uint8List encodeCmd(int cmd, int seq, [List<int> payload = const []]) =>
    Uint8List.fromList([cmd & 0xFF, seq & 0xFF, ...payload]);

Uint8List setTimePayload(DateTime now) {
  final b = ByteData(6)
    ..setUint32(0, now.toUtc().millisecondsSinceEpoch ~/ 1000, Endian.little)
    ..setInt16(4, now.timeZoneOffset.inMinutes, Endian.little);
  return b.buffer.asUint8List();
}

/// OLED text (right watch). Non-ASCII shows as '?' on the watch; the text is cut to [maxText] bytes
/// without splitting a UTF-8 character.
Uint8List displayTextPayload(String text, {bool prompt = false}) {
  final bytes = <int>[];
  for (final r in text.runes) {
    final enc = utf8.encode(String.fromCharCode(r));
    if (bytes.length + enc.length > maxText) break;
    bytes.addAll(enc);
  }
  return Uint8List.fromList([prompt ? 1 : 0, ...bytes]);
}

Uint8List playPayload(List<int> ids, {bool append = false}) {
  if (ids.isEmpty || ids.length > maxPlayIds) throw ArgumentError('1..$maxPlayIds track ids');
  final b = ByteData(2 + 2 * ids.length)
    ..setUint8(0, append ? 1 : 0)
    ..setUint8(1, ids.length);
  for (var i = 0; i < ids.length; i++) {
    b.setUint16(2 + 2 * i, ids[i], Endian.little);
  }
  return b.buffer.asUint8List();
}

// ---------------------------------------------------------------- events
sealed class WatchEvent {
  const WatchEvent(this.seq);
  final int seq;
}

class AckEvent extends WatchEvent {
  const AckEvent(super.seq, this.cmd, this.status);
  final int cmd, status;
  bool get ok => status == 0;
  String get text => ackText[status] ?? '$status';
}

class StatusEvent extends WatchEvent {
  const StatusEvent(
    super.seq, {
    required this.side,
    required this.dmp,
    required this.okMask,
    required this.state,
    required this.mtu,
    required this.uptimeS,
    required this.framesSent,
    required this.notifyFail,
    required this.sampleOverrun,
  });
  final WatchSide side;
  final bool dmp;
  final int okMask, state, mtu, uptimeS, framesSent, notifyFail, sampleOverrun;
  bool get streaming => state & 1 != 0;
  bool get biasOk => state & 2 != 0;
  bool get calibrating => state & 4 != 0;
  bool get timeSet => state & 8 != 0;
  bool get playing => state & 16 != 0;
}

class ButtonEvent extends WatchEvent {
  const ButtonEvent(super.seq, this.button, {required this.long});

  /// 1 = B1, 2 = B2.
  final int button;
  final bool long;
}

enum AudioState { started, done, error, stopped }

class AudioEvent extends WatchEvent {
  const AudioEvent(super.seq, this.state, this.track, this.reason);
  final AudioState state;
  final int track, reason;
  String get reasonText => audioReasonText[reason] ?? (reason == 0 ? '' : '$reason');
}

class HelloEvent extends WatchEvent {
  const HelloEvent(
    super.seq, {
    required this.proto,
    required this.side,
    required this.fw,
    required this.dmp,
    required this.nSensors,
    required this.rateHz,
    required this.caps,
    required this.accFsG,
    required this.minMtu,
  });
  final int proto, nSensors, rateHz, caps, accFsG, minMtu;
  final WatchSide side;
  final String fw;
  final bool dmp;
  bool get hasButtons => caps & capButtons != 0;
  bool get hasOled => caps & capOled != 0;
  bool get hasAudio => caps & capDfplayer != 0;
}

class PongEvent extends WatchEvent {
  const PongEvent(super.seq, this.tUs);
  final int tUs;
}

class GyroCalEvent extends WatchEvent {
  const GyroCalEvent(super.seq, this.result, this.okMask);

  /// 0 ok, 1 hand moved, 2 no sensor.
  final int result, okMask;
  String get text => const {0: 'OK', 1: 'tangan bergerak', 2: 'tidak ada sensor'}[result] ?? '$result';
}

class UnknownEvent extends WatchEvent {
  const UnknownEvent(super.seq, this.type);
  final int type;
}

WatchEvent decodeEvent(Uint8List data) {
  if (data.length < 2) throw const FormatException('event terlalu pendek');
  final t = data[0], seq = data[1];
  final p = ByteData.sublistView(data, 2);
  int u8(int o) => p.getUint8(o);
  int u16(int o) => p.getUint16(o, Endian.little);
  int u32(int o) => p.getUint32(o, Endian.little);
  WatchSide side(int v) => v == 0 ? WatchSide.left : WatchSide.right;
  return switch (t) {
    evAck => AckEvent(seq, u8(0), u8(1)),
    evStatus => StatusEvent(
      seq,
      side: side(u8(0)),
      dmp: u8(1) != 0,
      okMask: u8(2),
      state: u8(3),
      mtu: u16(4),
      uptimeS: u32(8),
      framesSent: u32(12),
      notifyFail: u32(16),
      sampleOverrun: u32(20),
    ),
    evButton => ButtonEvent(seq, u8(0), long: u8(1) == 2),
    evAudio => AudioEvent(
      seq,
      AudioState.values[(u8(0) - 1).clamp(0, 3)],
      u16(1),
      p.lengthInBytes > 3 ? u8(3) : 0,
    ),
    evHello => HelloEvent(
      seq,
      proto: u8(0),
      side: side(u8(1)),
      fw: '${u8(2)}.${u8(3)}',
      dmp: u8(4) != 0,
      nSensors: u8(5),
      rateHz: u16(6),
      caps: u16(8),
      accFsG: u8(14),
      minMtu: u8(15),
    ),
    evPong => PongEvent(seq, u32(0)),
    evGyroCal => GyroCalEvent(seq, u8(0), u8(1)),
    _ => UnknownEvent(seq, t),
  };
}

// ---------------------------------------------------------------- helpers
/// Left watch frame -> the frame a right watch on the mirror-image hand would send (`watch.mirror_frame`):
/// quaternion (w, -x, y, -z), gyro (-x, y, -z), acc (x, -y, z). Invalid (zero) quaternions stay zero.
WatchFrame mirrorFrame(WatchFrame f) {
  final q = Float64List(24);
  for (var s = 0; s < 6; s++) {
    q[s * 4] = f.q[s * 4];
    q[s * 4 + 1] = -f.q[s * 4 + 1];
    q[s * 4 + 2] = f.q[s * 4 + 2];
    q[s * 4 + 3] = -f.q[s * 4 + 3];
  }
  return WatchFrame(
    seq: f.seq,
    tUs: f.tUs,
    flags: f.flags,
    q: q,
    gyro: Float64List.fromList([-f.gyro[0], f.gyro[1], -f.gyro[2]]),
    acc: Float64List.fromList([f.acc[0], -f.acc[1], f.acc[2]]),
    okMask: f.okMask,
  );
}

/// Received / lost frames from the u16 sequence number (`watch.SeqTracker`).
class SeqTracker {
  int received = 0, lost = 0, resets = 0;
  int? last;

  /// Frames lost just before this one.
  int update(int seq) {
    var l = 0;
    final prev = last;
    if (prev != null) {
      final d = (seq - prev) & 0xFFFF;
      if (d == 0 || d > 0x8000) {
        resets++;
      } else {
        l = d - 1;
      }
    }
    last = seq;
    received++;
    lost += l;
    return l;
  }
}

/// 'PJTEMK' with '.' for invalid sensors (palm, jempol, telunjuk, tengah, manis, kelingking).
String maskLetters(int mask) => [for (var i = 0; i < 6; i++) (mask >> i) & 1 == 1 ? 'PJTEMK'[i] : '.'].join();
