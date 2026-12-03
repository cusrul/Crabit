import 'dart:convert';

/// One settings/preferences field as described by the watch.
///
/// The wire description is intentionally small (ASCII, <=191 bytes per chunk):
///   `schema=<version>:<index>/<count>;<field>;<field>...`
///   key,label,group,type,format,min,max,step[,value:label|value:label...]
enum SettingControl { toggle, range, choice }

enum SettingFormat { raw, percent, deciPercent, millis }

class SettingOption {
  const SettingOption(this.value, this.label);
  final int value;
  final String label;
}

class SettingField {
  const SettingField({
    required this.key,
    required this.label,
    required this.group,
    required this.control,
    required this.format,
    this.min = 0,
    this.max = 1,
    this.step = 1,
    this.options = const <SettingOption>[],
  });

  final String key;
  final String label;

  /// 0 = watch settings, 1 = watch preferences.
  final int group;
  final SettingControl control;
  final SettingFormat format;
  final int min;
  final int max;
  final int step;
  final List<SettingOption> options;

  int get divisions {
    if (step <= 0 || max <= min) return 0;
    return ((max - min) / step).round().clamp(1, 1000);
  }

  String formatValue(int value) => switch (format) {
        SettingFormat.percent => '$value%',
        SettingFormat.deciPercent => '${(value / 10).toStringAsFixed(1)}%',
        SettingFormat.millis =>
          value == 0 ? '关闭' : '${(value / 1000).round()} 秒',
        SettingFormat.raw => '$value',
      };

  bool accepts(int value) {
    if (value < min || value > max) return false;
    if (control == SettingControl.choice && options.isNotEmpty) {
      return options.any((option) => option.value == value);
    }
    return true;
  }
}

class WatchSettingsSchema {
  const WatchSettingsSchema({required this.version, required this.fields});

  final int version;
  final List<SettingField> fields;

  List<SettingField> ofGroup(int group) =>
      fields.where((field) => field.group == group).toList(growable: false);

  Set<String> get keys => fields.map((field) => field.key).toSet();

  static const WatchSettingsSchema builtIn =
      WatchSettingsSchema(version: 0, fields: _builtInFields);

  /// Parses and merges schema chunks. Returns null when the payload is not a
  /// valid, complete description; callers then keep the built-in list.
  static WatchSettingsSchema? assemble(Iterable<String> chunks) {
    final bodies = <int, String>{};
    int? version;
    int? count;
    for (final raw in chunks) {
      final match = _chunkPattern.firstMatch(raw);
      if (match == null) return null;
      final chunkVersion = int.tryParse(match.group(1)!);
      final index = int.tryParse(match.group(2)!);
      final total = int.tryParse(match.group(3)!);
      if (chunkVersion == null || index == null || total == null) return null;
      if (total < 1 || total > 16 || index < 0 || index >= total) return null;
      if (version != null && version != chunkVersion) return null;
      if (count != null && count != total) return null;
      if (bodies.containsKey(index)) return null;
      version = chunkVersion;
      count = total;
      bodies[index] = match.group(4)!;
    }
    if (version == null || count == null || bodies.length != count) return null;
    final body = <String>[];
    for (var index = 0; index < count; index++) {
      final chunk = bodies[index];
      if (chunk == null) return null;
      body.addAll(chunk.split(';').where((part) => part.isNotEmpty));
    }
    if (body.isEmpty || body.length > 64) return null;
    final fields = <SettingField>[];
    final seen = <String>{};
    for (final text in body) {
      final field = _parseField(text);
      if (field == null || !seen.add(field.key)) return null;
      fields.add(field);
    }
    return WatchSettingsSchema(version: version, fields: fields);
  }

  static final RegExp _chunkPattern =
      RegExp(r'^schema=(\d+):(\d+)/(\d+);(.*)$');

  static final RegExp _keyPattern = RegExp(r'^[a-z][a-z0-9_]{0,31}$');

  static SettingField? _parseField(String text) {
    final parts = text.split(',');
    if (parts.length < 8 || parts.length > 9) return null;
    final key = parts[0];
    if (!_keyPattern.hasMatch(key)) return null;
    final label = parts[1];
    if (label.isEmpty || utf8.encode(label).length > 32) return null;
    final group = int.tryParse(parts[2]);
    final control = switch (parts[3]) {
      'b' => SettingControl.toggle,
      'r' => SettingControl.range,
      'e' => SettingControl.choice,
      _ => null,
    };
    final format = switch (parts[4]) {
      'p' => SettingFormat.percent,
      'd' => SettingFormat.deciPercent,
      't' => SettingFormat.millis,
      'n' => SettingFormat.raw,
      _ => null,
    };
    final min = int.tryParse(parts[5]);
    final max = int.tryParse(parts[6]);
    final step = int.tryParse(parts[7]);
    if (group == null || group < 0 || group > 1) return null;
    if (control == null || format == null) return null;
    if (min == null || max == null || step == null) return null;
    if (max < min || step < 0 || max - min > 86400000) return null;

    final options = <SettingOption>[];
    if (parts.length > 8 && parts[8].isNotEmpty) {
      final seenValues = <int>{};
      for (final entry in parts[8].split('|')) {
        final separator = entry.indexOf(':');
        if (separator <= 0) return null;
        final value = int.tryParse(entry.substring(0, separator));
        final optionLabel = entry.substring(separator + 1);
        if (value == null || optionLabel.isEmpty) return null;
        if (!seenValues.add(value)) return null;
        if (max > min && (value < min || value > max)) return null;
        options.add(SettingOption(value, optionLabel));
      }
    }
    if (control == SettingControl.choice && options.isEmpty) return null;
    if (control != SettingControl.choice && options.isNotEmpty) return null;

    return SettingField(
      key: key,
      label: label,
      group: group,
      control: control,
      format: format,
      min: min,
      max: max,
      step: step,
      options: List<SettingOption>.unmodifiable(options),
    );
  }
}

// Mirrors firmware/shared/settings_schema.h for watches that predate the
// schema command. Keep both lists aligned when a field is added.
const List<SettingField> _builtInFields = <SettingField>[
  SettingField(
      key: 'brightness',
      label: '亮度',
      group: 0,
      control: SettingControl.range,
      format: SettingFormat.deciPercent,
      max: 1000,
      step: 10),
  SettingField(
      key: 'invert',
      label: '反色显示',
      group: 0,
      control: SettingControl.toggle,
      format: SettingFormat.raw),
  SettingField(
      key: 'screen_off_ms',
      label: '息屏时间',
      group: 0,
      control: SettingControl.choice,
      format: SettingFormat.millis,
      max: 86400000,
      options: <SettingOption>[
        SettingOption(3000, '3秒'),
        SettingOption(5000, '5秒'),
        SettingOption(10000, '10秒'),
        SettingOption(15000, '15秒'),
        SettingOption(30000, '30秒'),
      ]),
  SettingField(
      key: 'deep_sleep_ms',
      label: '息屏后深度休眠延迟',
      group: 0,
      control: SettingControl.choice,
      format: SettingFormat.millis,
      max: 86400000,
      options: <SettingOption>[
        SettingOption(0, '不进入'),
        SettingOption(5000, '5秒'),
        SettingOption(10000, '10秒'),
        SettingOption(15000, '15秒'),
        SettingOption(30000, '30秒'),
        SettingOption(60000, '60秒'),
      ]),
  SettingField(
      key: 'pat',
      label: '触摸操作（PAT）',
      group: 1,
      control: SettingControl.toggle,
      format: SettingFormat.raw),
  SettingField(
      key: 'qmi',
      label: '倾斜操作（QMI）',
      group: 1,
      control: SettingControl.toggle,
      format: SettingFormat.raw),
  SettingField(
      key: 'lift',
      label: '抬腕唤醒',
      group: 1,
      control: SettingControl.toggle,
      format: SettingFormat.raw),
  SettingField(
      key: 'tap',
      label: '敲击唤醒',
      group: 1,
      control: SettingControl.toggle,
      format: SettingFormat.raw),
  SettingField(
      key: 'sound',
      label: '声音反馈',
      group: 1,
      control: SettingControl.toggle,
      format: SettingFormat.raw),
  SettingField(
      key: 'led',
      label: '灯光反馈',
      group: 1,
      control: SettingControl.toggle,
      format: SettingFormat.raw),
  SettingField(
      key: 'volume',
      label: '音量',
      group: 1,
      control: SettingControl.range,
      format: SettingFormat.percent,
      max: 100),
  SettingField(
      key: 'led_level',
      label: '灯光强度',
      group: 1,
      control: SettingControl.range,
      format: SettingFormat.percent,
      max: 100),
  SettingField(
      key: 'face',
       label: '表盘',
      group: 1,
      control: SettingControl.choice,
      format: SettingFormat.raw,
       max: 5,
      options: <SettingOption>[
        SettingOption(0, '反白底栏'),
        SettingOption(1, '点阵'),
        SettingOption(2, '极简'),
        SettingOption(3, '左右分区'),
         SettingOption(4, '双行时刻'),
         SettingOption(5, 'LULU'),
      ]),
];
