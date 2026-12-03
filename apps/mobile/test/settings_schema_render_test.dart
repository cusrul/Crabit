import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/core/settings/preferences_gateway.dart';
import 'package:crabit_watch_app/core/settings/preferences_protocol.dart';
import 'package:crabit_watch_app/core/settings/settings_gateway.dart';
import 'package:crabit_watch_app/core/settings/settings_protocol.dart';
import 'package:crabit_watch_app/core/settings/settings_schema.dart';
import 'package:crabit_watch_app/presentation/pages/settings/settings_page.dart';
import 'package:crabit_watch_app/presentation/widgets/watch_preferences_panel.dart';

const _settings = WatchSettings(
    brightness: 500, invert: false, screenOffMs: 3000, deepSleepMs: 10000);

const _preferences = WatchPreferences(
    pat: true,
    qmi: false,
    lift: true,
    tap: false,
    sound: true,
    led: false,
    volume: 40,
    ledLevel: 20,
    face: 1,
    deepSleep: true);

String _chunk(int index, int count, List<String> fields) =>
    'schema=9:$index/$count;${fields.join(';')}';

final _schema = WatchSettingsSchema.assemble([
  _chunk(0, 2, [
    'brightness,亮度,0,r,d,0,1000,10',
    'invert,反色显示,0,b,n,0,1,1',
    'screen_off_ms,息屏时间,0,e,t,0,0,0,3000:3秒|5000:5秒',
    'deep_sleep_ms,息屏后深度休眠延迟,0,e,t,0,0,0,0:不进入|10000:10秒',
    'auto_lock,自动上锁,0,b,n,0,1,1',
  ]),
  _chunk(1, 2, [
    'pat,触摸操作（PAT）,1,b,n,0,1,1',
    'qmi,倾斜操作（QMI）,1,b,n,0,1,1',
    'lift,抬腕唤醒,1,b,n,0,1,1',
    'tap,敲击唤醒,1,b,n,0,1,1',
    'sound,声音反馈,1,b,n,0,1,1',
    'led,灯光反馈,1,b,n,0,1,1',
    'volume,音量,1,r,p,0,100,1',
    'led_level,灯光强度,1,r,p,0,100,1',
    'face,表盘,1,e,n,0,4,1,0:反白底栏|1:点阵',
    'haptic,振动反馈,1,b,n,0,1,1',
  ]),
])!;

class _SchemaSettingsGateway extends ChangeNotifier
    implements SettingsGateway, SettingsSchemaSource {
  Map<String, int> values = {
    ..._settings.fields,
    'auto_lock': 0,
  };
  final writes = <Map<String, int>>[];

  @override
  Stream<SettingsReply> get watchChanges => const Stream<SettingsReply>.empty();

  @override
  bool get ready => true;

  @override
  Future<WatchSettingsSchema?> readSchema() async => _schema;

  SettingsReply _reply(String result) =>
      SettingsReply(result, 'none', 'unchanged', _settings, values: Map.of(values));

  @override
  Future<SettingsReply> read() async => _reply('snapshot');

  @override
  Future<SettingsReply> apply(Map<String, int> patch) async {
    writes.add(Map.of(patch));
    values = {...values, ...patch};
    return _reply('saved');
  }
}

class _SchemaPreferencesGateway extends ChangeNotifier
    implements PreferencesGateway {
  Map<String, int> values = {
    ..._preferences.fields,
    'deep_sleep': 1,
    'haptic': 0,
  };
  final writes = <Map<String, int>>[];

  @override
  Stream<PreferencesReply> get watchChanges =>
      const Stream<PreferencesReply>.empty();

  @override
  bool get ready => true;

  PreferencesReply _reply(String result) =>
      PreferencesReply(result, 'none', _preferences, rawValues: Map.of(values));

  @override
  Future<PreferencesReply> read() async => _reply('snapshot');

  @override
  Future<PreferencesReply> apply(Map<String, int> patch) async {
    writes.add(Map.of(patch));
    values = {...values, ...patch};
    return _reply('saved');
  }
}

class _Remembered extends ChangeNotifier
    implements RememberedConnectionPreference {
  @override
  bool get enabled => false;
  @override
  bool get saving => false;
  @override
  String get status => '连接偏好已关闭';
  @override
  bool get hasRememberedDevice => false;
  @override
  Future<void> setEnabled(bool value) async {}
}

void main() {
  testWidgets('renders and submits a settings field added by the watch',
      (tester) async {
    final settings = _SchemaSettingsGateway();
    final preferences = _SchemaPreferencesGateway();

    await tester.pumpWidget(MaterialApp(
      home: SettingsPage(
        gateway: settings,
        preferencesGateway: preferences,
        rememberedConnection: _Remembered(),
      ),
    ));
    await tester.pumpAndSettle();

    final autoLock = find.byKey(const Key('settings-auto-lock'));
    await tester.scrollUntilVisible(autoLock, 200);
    await tester.pumpAndSettle();
    expect(tester.widget<SwitchListTile>(autoLock).value, isFalse);

    await tester.tap(autoLock);
    await tester.pump();
    final apply = find.byKey(const Key('settings-apply'));
    await tester.scrollUntilVisible(apply, 200);
    await tester.pumpAndSettle();
    await tester.tap(apply);
    await tester.pumpAndSettle();

    expect(settings.writes, [
      {'auto_lock': 1}
    ]);
  });

  testWidgets('renders a preferences field added by the watch', (tester) async {
    final preferences = _SchemaPreferencesGateway();
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: WatchPreferencesPanel(gateway: preferences, schema: _schema),
        ),
      ),
    ));
    await tester.pumpAndSettle();

    final haptic = find.byKey(const Key('prefs-haptic'));
    await tester.scrollUntilVisible(haptic, 200);
    await tester.pumpAndSettle();
    expect(tester.widget<SwitchListTile>(haptic).value, isFalse);

    await tester.tap(haptic);
    await tester.pump();
    final apply = find.byKey(const Key('prefs-apply'));
    await tester.scrollUntilVisible(apply, 200);
    await tester.pumpAndSettle();
    await tester.tap(apply);
    await tester.pumpAndSettle();

    expect(preferences.writes, [
      {'haptic': 1}
    ]);

    await tester.pumpWidget(const SizedBox.shrink());
    preferences.dispose();
  });
}
