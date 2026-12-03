import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/core/managers/ble_manager.dart';
import 'package:crabit_watch_app/core/settings/preferences_controller.dart';
import 'package:crabit_watch_app/core/settings/preferences_gateway.dart';
import 'package:crabit_watch_app/core/settings/preferences_protocol.dart';
import 'package:crabit_watch_app/core/settings/settings_controller.dart';
import 'package:crabit_watch_app/core/settings/settings_gateway.dart';
import 'package:crabit_watch_app/core/settings/settings_protocol.dart';

const _settings = WatchSettings(
    brightness: 300, invert: false, screenOffMs: 3000, deepSleepMs: 10000);

SettingsReply _reply(WatchSettings value, {String result = 'saved'}) =>
    SettingsReply(result, 'none', 'unchanged', value);

class _SettingsGateway extends ChangeNotifier implements SettingsGateway {
  @override
  bool ready = true;
  final changes = StreamController<SettingsReply>.broadcast();
  SettingsReply current = _reply(_settings, result: 'snapshot');
  Completer<SettingsReply>? applyGate;

  @override
  Stream<SettingsReply> get watchChanges => changes.stream;

  @override
  Future<SettingsReply> read() async => current;

  @override
  Future<SettingsReply> apply(Map<String, int> patch) {
    final gate = applyGate;
    if (gate != null) return gate.future;
    return Future.value(current);
  }
}

const _preferences = WatchPreferences(
    pat: true,
    qmi: true,
    lift: true,
    tap: true,
    sound: true,
    led: true,
    volume: 50,
    ledLevel: 8,
    face: 0,
    deepSleep: false);

PreferencesReply _prefsReply(WatchPreferences value,
        {String result = 'saved'}) =>
    PreferencesReply(result, 'none', value);

class _PreferencesGateway extends ChangeNotifier implements PreferencesGateway {
  @override
  bool ready = true;
  final changes = StreamController<PreferencesReply>.broadcast();
  PreferencesReply current = _prefsReply(_preferences, result: 'snapshot');

  @override
  Stream<PreferencesReply> get watchChanges => changes.stream;

  @override
  Future<PreferencesReply> read() async => current;

  @override
  Future<PreferencesReply> apply(Map<String, int> patch) async => current;
}

Future<void> _settle() => Future<void>.delayed(Duration.zero);

void main() {
  test('a clean settings page follows an on-watch save', () async {
    final gateway = _SettingsGateway();
    final controller = SettingsController(gateway);
    await _settle();
    expect(controller.applied!.brightness, 300);

    gateway.changes.add(_reply(
        const WatchSettings(
            brightness: 700,
            invert: true,
            screenOffMs: 15000,
            deepSleepMs: 0)));
    await _settle();

    expect(controller.applied!.brightness, 700);
    expect(controller.draft!.invert, isTrue);
    expect(controller.message, contains('已同步'));
    controller.dispose();
  });

  test('an unsaved settings draft is never overwritten by a watch change',
      () async {
    final gateway = _SettingsGateway();
    final controller = SettingsController(gateway);
    await _settle();

    controller.edit(controller.draft!.copyWith(brightness: 900));
    gateway.changes.add(_reply(const WatchSettings(
        brightness: 100, invert: false, screenOffMs: 5000, deepSleepMs: 1000)));
    await _settle();

    expect(controller.draft!.brightness, 900);
    expect(controller.applied!.brightness, 300);
    expect(controller.message, contains('手表端已修改'));
    controller.dispose();
  });

  test('a settings push during a phone write is ignored', () async {
    final gateway = _SettingsGateway();
    final controller = SettingsController(gateway);
    await _settle();

    controller.edit(controller.draft!.copyWith(brightness: 400));
    gateway.applyGate = Completer<SettingsReply>();
    final pending = controller.apply();
    await _settle();
    expect(controller.busy, isTrue);

    gateway.changes.add(_reply(const WatchSettings(
        brightness: 999, invert: true, screenOffMs: 1000, deepSleepMs: 0)));
    await _settle();
    expect(controller.applied!.brightness, 300);

    gateway.applyGate!.complete(_reply(controller.draft!));
    await pending;
    expect(controller.applied!.brightness, 400);
    controller.dispose();
  });

  test('a clean preferences panel follows an on-watch save', () async {
    final gateway = _PreferencesGateway();
    final controller = PreferencesController(gateway);
    await _settle();
    expect(controller.applied!.volume, 50);

    gateway.changes.add(_prefsReply(_preferences.copyWith(volume: 80, face: 2)));
    await _settle();

    expect(controller.applied!.volume, 80);
    expect(controller.draft!.face, 2);
    expect(controller.message, contains('已同步'));
    controller.dispose();
  });

  test('an unsaved preferences draft keeps its values on a watch change',
      () async {
    final gateway = _PreferencesGateway();
    final controller = PreferencesController(gateway);
    await _settle();

    controller.edit(controller.draft!.copyWith(volume: 20));
    gateway.changes.add(_prefsReply(_preferences.copyWith(volume: 90)));
    await _settle();

    expect(controller.draft!.volume, 20);
    expect(controller.applied!.volume, 50);
    expect(controller.message, contains('手表端已修改'));
    controller.dispose();
  });

  test('only uncorrelated settings/preferences frames become watch events',
      () {
    final settings = watchEventFromJson(
        {'t': 'sys/settings', 'v': 'result=saved', 'i': 0});
    expect(settings?.topic, 'sys/settings');
    expect(settings?.value, 'result=saved');
    expect(
        watchEventFromJson({'t': 'sys/prefs', 'v': 'result=saved'})?.topic,
        'sys/prefs');
    expect(
        watchEventFromJson({'t': 'sys/settings', 'v': 'result=saved', 'i': 7}),
        isNull,
        reason: 'correlated replies stay on the request path');
    expect(watchEventFromJson({'t': 'diag/battery', 'v': '1', 'i': 0}), isNull);
  });
}
