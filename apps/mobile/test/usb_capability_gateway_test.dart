import 'dart:async';

import 'package:crabit_watch_app/core/managers/ble_manager.dart';
import 'package:crabit_watch_app/core/usb/usb_device_gateway.dart';
import 'package:crabit_watch_app/core/usb/usb_script_protocol.dart';
import 'package:flutter_test/flutter_test.dart';

class FakeManager implements BleManager {
  bool ready = true;
  int epoch = 1;
  final calls = <(String, String)>[];
  Future<DiagnosticEvent> Function()? respond;

  @override
  bool get isProductReady => ready;

  @override
  int get connectionEpoch => epoch;

  @override
  Future<DiagnosticEvent> requestDeviceChecked(String topic, String value,
      {Duration timeout = const Duration(seconds: 4)}) {
    calls.add((topic, value));
    return respond!();
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

DiagnosticEvent reply(String value, {String topic = 'app/usb'}) =>
    DiagnosticEvent(topic: topic, value: value, requestId: '1');

void main() {
  test('discovery uses exact token and caches only within ready epoch', () async {
    final manager = FakeManager()
      ..respond = () async => reply('keyboard=standard-v1');
    final gateway = BleUsbDeviceGateway(manager: manager);
    expect(gateway.keyboardCapability, UsbKeyboardCapability.legacy);
    expect(await gateway.discoverKeyboardCapability(),
        UsbKeyboardCapability.standardV1);
    expect(manager.calls, [('app/usb', 'capabilities')]);
    expect(await gateway.discoverKeyboardCapability(),
        UsbKeyboardCapability.standardV1);
    expect(manager.calls.length, 1);
    manager.ready = false;
    expect(gateway.keyboardCapability, UsbKeyboardCapability.legacy);
    manager.epoch++;
    manager.ready = true;
    expect(gateway.keyboardCapability, UsbKeyboardCapability.legacy);

    for (final event in [
      reply('keyboard=standard-v1;other=1'),
      reply('keyboard=standard-v1 '),
      reply('keyboard=standard-v1', topic: 'other'),
    ]) {
      manager.epoch++;
      manager.respond = () async => event;
      expect(await gateway.discoverKeyboardCapability(),
          UsbKeyboardCapability.legacy);
    }
    manager.epoch++;
    manager.respond = () async => throw StateError('old device');
    expect(await gateway.discoverKeyboardCapability(),
        UsbKeyboardCapability.legacy);
  });

  test('in-flight discovery cannot cache a reply from a stale epoch', () async {
    final pending = Completer<DiagnosticEvent>();
    final manager = FakeManager()..respond = () => pending.future;
    final gateway = BleUsbDeviceGateway(manager: manager);
    final discovery = gateway.discoverKeyboardCapability();
    manager.ready = false;
    manager.epoch++;
    manager.ready = true;
    pending.complete(reply('keyboard=standard-v1'));
    await expectLater(discovery, throwsStateError);
    expect(gateway.keyboardCapability, UsbKeyboardCapability.legacy);
    manager.respond = () async => reply('keyboard=standard-v1');
    expect(await gateway.discoverKeyboardCapability(),
        UsbKeyboardCapability.standardV1);
    expect(manager.calls.length, 2);
  });
}
