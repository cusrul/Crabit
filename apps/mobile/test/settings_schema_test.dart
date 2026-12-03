import 'package:flutter_test/flutter_test.dart';
import 'package:crabit_watch_app/core/settings/settings_schema.dart';

String _chunk(int version, int index, int count, List<String> fields) =>
    'schema=$version:$index/$count;${fields.join(';')}';

void main() {
  test('assembles ordered chunks and keeps the built-in keys in sync', () {
    final schema = WatchSettingsSchema.assemble([
      _chunk(3, 0, 2, [
        'brightness,亮度,0,r,d,0,1000,10',
        'invert,反色显示,0,b,n,0,1,1',
      ]),
      _chunk(3, 1, 2, [
        'auto_lock,自动上锁,0,b,n,0,1,1',
        'bedtime,睡眠模式,0,e,t,0,0,0,0:关闭|600000:10分钟',
      ]),
    ]);
    expect(schema, isNotNull);
    expect(schema!.version, 3);
    expect(schema.keys, containsAll(<String>['brightness', 'auto_lock', 'bedtime']));
    final bedtime = schema.fields.firstWhere((field) => field.key == 'bedtime');
    expect(bedtime.control, SettingControl.choice);
    expect(bedtime.options.last.label, '10分钟');

    final builtIn = WatchSettingsSchema.builtIn;
    for (final key in [
      'brightness',
      'invert',
      'screen_off_ms',
      'deep_sleep_ms',
      'pat',
      'qmi',
      'lift',
      'tap',
      'sound',
      'led',
      'volume',
      'led_level',
      'face',
    ]) {
      expect(builtIn.keys, contains(key), reason: 'built-in schema lacks $key');
    }
  });

  test('rejects incomplete, inconsistent, duplicate, and malformed chunks', () {
    for (final chunks in <List<String>>[
      <String>[],
      [_chunk(1, 0, 2, ['brightness,亮度,0,r,d,0,1000,10'])],
      [
        _chunk(1, 0, 2, ['brightness,亮度,0,r,d,0,1000,10']),
        _chunk(2, 1, 2, ['invert,反色,0,b,n,0,1,1']),
      ],
      [
        _chunk(1, 0, 1, ['brightness,亮度,0,r,d,0,1000,10']),
        _chunk(1, 0, 1, ['invert,反色,0,b,n,0,1,1']),
      ],
      [_chunk(1, 0, 1, ['brightness,亮度,0,x,n,0,1000,10'])],
      [_chunk(1, 0, 1, ['brightness,亮度,0,r,d,0,1000'])],
      [_chunk(1, 0, 1, ['face,表盘,1,e,n,0,4,1'])],
      [_chunk(1, 0, 1, ['brightness,亮度,0,r,d,0,1000,10,7:七'])],
    ]) {
      expect(WatchSettingsSchema.assemble(chunks), isNull);
    }
  });

  test('formats values per unit without touching raw choice values', () {
    final schema = WatchSettingsSchema.assemble([
      _chunk(1, 0, 1, [
        'brightness,亮度,0,r,d,0,1000,10',
        'volume,音量,1,r,p,0,100,1',
        'sleep,休眠,0,e,t,0,600000,0,0:关闭|600000:10分钟',
      ]),
    ])!;
    final brightness = schema.fields[0];
    final volume = schema.fields[1];
    final sleep = schema.fields[2];
    expect(brightness.formatValue(745), '74.5%');
    expect(volume.formatValue(37), '37%');
    expect(sleep.formatValue(0), '关闭');
    expect(sleep.formatValue(600000), '600 秒');
    expect(brightness.divisions, 100);
  });
}
