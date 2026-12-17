/// Bluetooth transport for the watches, abstract so everything above it runs in tests without a radio.
library;

import 'dart:typed_data';

import 'protocol.dart';

class FoundWatch {
  const FoundWatch(this.id, this.name, this.rssi);

  /// Platform id (Android: MAC address).
  final String id;
  final String name;
  final int rssi;

  /// From the advertised name; null if the name was not received (still a Signova watch by its service UUID).
  WatchSide? get side => sideFromName(name);
}

enum AdapterState { unknown, unavailable, unauthorized, off, on }

abstract class WatchTransport {
  /// Bluetooth adapter state (on, off, no permission...).
  Stream<AdapterState> get adapter;

  /// Ask the user to switch Bluetooth on (Android).
  Future<void> turnOn();

  /// Watches advertising the Signova service; each event is the full list so far. Ends after [timeout].
  Stream<List<FoundWatch>> scan({Duration timeout = const Duration(seconds: 8)});

  Future<void> stopScan();

  /// Connect, request the MTU, discover the service and subscribe FRAME + EVENT.
  /// Throws [WatchLinkException] with an Indonesian message on failure.
  Future<WatchLink> connect(String id, {Duration timeout = const Duration(seconds: 15)});
}

abstract class WatchLink {
  String get id;
  int get mtu;
  Stream<Uint8List> get frames;
  Stream<Uint8List> get events;

  /// Write a command (with response).
  Future<void> write(Uint8List data);

  /// Completes once when the connection is lost (or [disconnect] was called).
  Future<void> get done;
  Future<void> disconnect();
}

class WatchLinkException implements Exception {
  const WatchLinkException(this.message);
  final String message;
  @override
  String toString() => message;
}
