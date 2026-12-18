/// [WatchTransport] over `flutter_blue_plus` (1.x, BSD-3).
library;

import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter_blue_plus/flutter_blue_plus.dart' as fbp;

import 'link.dart';
import 'protocol.dart';

class FbpTransport implements WatchTransport {
  static final _svc = fbp.Guid(svcUuid);

  @override
  Stream<AdapterState> get adapter => fbp.FlutterBluePlus.adapterState.map(
    (s) => switch (s) {
      fbp.BluetoothAdapterState.on => AdapterState.on,
      fbp.BluetoothAdapterState.off || fbp.BluetoothAdapterState.turningOff => AdapterState.off,
      fbp.BluetoothAdapterState.unauthorized => AdapterState.unauthorized,
      fbp.BluetoothAdapterState.unavailable => AdapterState.unavailable,
      _ => AdapterState.unknown,
    },
  );

  @override
  Future<void> turnOn() async {
    try {
      await fbp.FlutterBluePlus.turnOn();
    } catch (e) {
      debugPrint('FbpTransport.turnOn: $e');
    }
  }

  @override
  Stream<List<FoundWatch>> scan({Duration timeout = const Duration(seconds: 8)}) async* {
    final found = <String, FoundWatch>{};
    final results = fbp.FlutterBluePlus.onScanResults; // cleared between scans
    final controller = StreamController<List<FoundWatch>>();
    final sub = results.listen((list) {
      for (final r in list) {
        if (!r.advertisementData.serviceUuids.contains(_svc) && sideFromName(r.advertisementData.advName) == null) {
          continue;
        }
        final name = r.advertisementData.advName.isNotEmpty ? r.advertisementData.advName : r.device.platformName;
        found[r.device.remoteId.str] = FoundWatch(r.device.remoteId.str, name, r.rssi);
      }
      controller.add(found.values.toList()..sort((a, b) => b.rssi.compareTo(a.rssi)));
    });
    try {
      await fbp.FlutterBluePlus.startScan(withServices: [_svc], timeout: timeout);
    } catch (e) {
      await sub.cancel();
      throw WatchLinkException('Pencarian Bluetooth gagal: $e');
    }
    // the scan ends by itself after [timeout]
    unawaited(
      fbp.FlutterBluePlus.isScanning.where((s) => !s).first.then((_) async {
        await sub.cancel();
        await controller.close();
      }),
    );
    yield* controller.stream;
  }

  @override
  Future<void> stopScan() => fbp.FlutterBluePlus.stopScan();

  @override
  Future<WatchLink> connect(String id, {Duration timeout = const Duration(seconds: 15)}) async {
    final dev = fbp.BluetoothDevice.fromId(id);
    try {
      await dev.connect(timeout: timeout, mtu: 247);
    } catch (e) {
      throw WatchLinkException('Tidak bisa tersambung ke wristband ($e)');
    }
    try {
      // 50 frames/s: ask for the short connection interval
      try {
        await dev.requestConnectionPriority(connectionPriorityRequest: fbp.ConnectionPriority.high);
      } catch (_) {}
      final services = await dev.discoverServices();
      final svc = services.where((s) => s.uuid == _svc).firstOrNull;
      if (svc == null) throw const WatchLinkException('Perangkat ini bukan wristband Signova (service tidak ada)');
      fbp.BluetoothCharacteristic? ch(String uuid) =>
          svc.characteristics.where((c) => c.uuid == fbp.Guid(uuid)).firstOrNull;
      final cmd = ch(cmdUuid), frame = ch(frameUuid), event = ch(eventUuid);
      if (cmd == null || frame == null || event == null) {
        throw const WatchLinkException('Karakteristik wristband tidak lengkap (firmware lama?)');
      }
      final link = _FbpLink(dev, cmd, frame, event);
      await event.setNotifyValue(true);
      await frame.setNotifyValue(true);
      return link;
    } catch (e) {
      await dev.disconnect();
      if (e is WatchLinkException) rethrow;
      throw WatchLinkException('Gagal menyiapkan sambungan wristband ($e)');
    }
  }
}

class _FbpLink implements WatchLink {
  _FbpLink(this._dev, this._cmd, fbp.BluetoothCharacteristic frame, fbp.BluetoothCharacteristic event) {
    _subs.add(frame.onValueReceived.listen((v) => _frames.add(Uint8List.fromList(v))));
    _subs.add(event.onValueReceived.listen((v) => _events.add(Uint8List.fromList(v))));
    _subs.add(
      _dev.connectionState.listen((s) {
        if (s == fbp.BluetoothConnectionState.disconnected) _close();
      }),
    );
  }

  final fbp.BluetoothDevice _dev;
  final fbp.BluetoothCharacteristic _cmd;
  final _frames = StreamController<Uint8List>.broadcast();
  final _events = StreamController<Uint8List>.broadcast();
  final _done = Completer<void>();
  final List<StreamSubscription> _subs = [];

  @override
  String get id => _dev.remoteId.str;
  @override
  int get mtu => _dev.mtuNow;
  @override
  Stream<Uint8List> get frames => _frames.stream;
  @override
  Stream<Uint8List> get events => _events.stream;
  @override
  Future<void> get done => _done.future;

  @override
  Future<void> write(Uint8List data) => _cmd.write(data, withoutResponse: false);

  void _close() {
    if (_done.isCompleted) return;
    for (final s in _subs) {
      s.cancel();
    }
    _frames.close();
    _events.close();
    _done.complete();
  }

  @override
  Future<void> disconnect() async {
    try {
      await _dev.disconnect();
    } finally {
      _close();
    }
  }
}
