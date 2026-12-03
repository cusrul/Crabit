import 'package:flutter/material.dart';

import '../../core/settings/settings_schema.dart';
import 'slider_overlay_scope.dart';

/// Renders watch-described settings/preferences fields with the three
/// supported controls. Existing special cases (brightness preview, watch-face
/// names, custom device delay values) are kept, while any new field the watch
/// announces appears without an app release.
class SchemaFields extends StatelessWidget {
  const SchemaFields({
    super.key,
    required this.group,
    required this.schema,
    required this.values,
    required this.editable,
    required this.onChanged,
    this.disabledKeys = const <String>{},
  });

  final int group;
  final WatchSettingsSchema schema;
  final Map<String, int> values;
  final bool editable;
  final void Function(String key, int value) onChanged;
  final Set<String> disabledKeys;

  @override
  Widget build(BuildContext context) {
    final fields = schema.ofGroup(group);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        for (final field in fields) _field(context, field),
      ],
    );
  }

  Widget _field(BuildContext context, SettingField field) {
    final value = values[field.key];
    final enabled = editable && !disabledKeys.contains(field.key) && value != null;
    switch (field.control) {
      case SettingControl.toggle:
        return SwitchListTile(
          key: Key(_baseKey(field)),
          contentPadding: EdgeInsets.zero,
          title: Text(field.label),
          value: value == 1,
          onChanged: enabled
              ? (next) => onChanged(field.key, next ? 1 : 0)
              : null,
        );
      case SettingControl.range:
        final current = (value ?? field.min).clamp(field.min, field.max);
        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('${field.label} · ${field.formatValue(current)}'),
            SliderOverlayScope(
              child: Slider(
                key: Key(_baseKey(field)),
                min: field.min.toDouble(),
                max: field.max.toDouble(),
                divisions: field.divisions,
                value: current.toDouble(),
                onChanged: enabled
                    ? (next) => onChanged(field.key, _snap(field, next))
                    : null,
              ),
            ),
          ],
        );
      case SettingControl.choice:
        final options = <SettingOption>[...field.options];
        final isKnown = value == null ||
            options.any((option) => option.value == value);
        if (value != null && !isKnown) {
          options.add(SettingOption(value, _customLabel(field, value)));
        }
        return DropdownButtonFormField<int>(
          key: Key('${_baseKey(field)}-${value ?? 'none'}'),
          initialValue: value,
          isExpanded: true,
          decoration: InputDecoration(labelText: field.label),
          items: [
            for (final option in options)
              DropdownMenuItem(
                value: option.value,
                child: Text(option.label),
              ),
          ],
          onChanged: enabled && options.isNotEmpty
              ? (next) {
                  if (next != null) onChanged(field.key, next);
                }
              : null,
        );
    }
  }

  int _snap(SettingField field, double next) {
    if (field.step <= 0) return next.round().clamp(field.min, field.max);
    final steps = ((next - field.min) / field.step).round();
    return (field.min + steps * field.step).clamp(field.min, field.max);
  }

  String _customLabel(SettingField field, int value) =>
      field.format == SettingFormat.millis
          ? '$value ms（设备自定义）'
          : '${field.formatValue(value)}（设备自定义）';

  String _baseKey(SettingField field) {
    if (group == 0) {
      if (field.key == 'screen_off_ms') return 'settings-screen-off';
      if (field.key == 'deep_sleep_ms') return 'settings-sleep';
      return 'settings-${field.key.replaceAll('_', '-')}';
    }
    return 'prefs-${field.key.replaceAll('_', '-')}';
  }
}
