import 'package:flutter/foundation.dart';
import '../managers/ble_manager.dart';
import 'settings_protocol.dart';
import 'settings_schema.dart';

/// Optional capability: a watch that can describe its own settings list.
/// Older firmware answers the schema query with an ordinary invalid reply, so
/// gateways that do not implement this simply keep the built-in schema.
abstract interface class SettingsSchemaSource {
  Future<WatchSettingsSchema?> readSchema();
}

/// Injectable boundary; no scan, connect, token, retry or transport ownership.
abstract class SettingsGateway implements Listenable {
  bool get ready;
  Future<SettingsReply> read();
  Future<SettingsReply> apply(Map<String, int> patch);

  /// Watch-originated saved snapshots (request id 0). The controller uses
  /// these to follow changes made on the watch itself.
  Stream<SettingsReply> get watchChanges;
}

class BleSettingsGateway extends ChangeNotifier
    implements SettingsGateway, SettingsSchemaSource {
  BleSettingsGateway(this._ble) {
    for (final source in _sources) {
      source.addListener(notifyListeners);
    }
  }
  final BleManager _ble;
  Iterable<Listenable> get _sources =>
      [_ble.isConnected, _ble.isAuthenticated, _ble.pairTransferStatus];
  @override
  bool get ready => _ble.isProductReady;
  @override
  Future<SettingsReply> read() => _request(settingsReadTopic, 'read');
  @override
  Future<SettingsReply> apply(Map<String, int> patch) =>
      _request(settingsSetTopic, encodeSettingsPatch(patch));
  @override
  Stream<SettingsReply> get watchChanges async* {
    await for (final event in _ble.watchEvents) {
      if (event.topic != settingsReadTopic) continue;
      try {
        yield SettingsReply.parse(event.value);
      } on FormatException {
        // A future watch may add fields this app does not know yet. The
        // tolerant parser keeps the known values; a truly malformed frame is
        // ignored rather than breaking the stream.
      }
    }
  }

  /// Requests the watch-owned schema chunks. Stops at the first reply that is
  /// not a schema chunk; older firmware therefore falls back to the built-in
  /// list after a single ordinary reply.
  @override
  Future<WatchSettingsSchema?> readSchema() async {
    if (!ready) return null;
    final chunks = <String>[];
    for (var index = 0; index < 16; index++) {
      final event =
          await _ble.requestDeviceChecked(settingsReadTopic, 'schema:$index');
      final id = int.tryParse(event.requestId ?? '');
      if (event.topic != settingsReadTopic ||
          id == null ||
          id < 1 ||
          id > 65535) {
        throw const FormatException('Uncorrelated schema reply');
      }
      if (!event.value.startsWith('schema=')) break;
      chunks.add(event.value);
    }
    return WatchSettingsSchema.assemble(chunks);
  }
  Future<SettingsReply> _request(String topic, String value) async {
    if (!ready) throw StateError('Settings offline');
    // Device-scoped checked requests preserve the business reply correlation;
    // settings are not diagnostic traffic and must not use the diag allowlist.
    final event = await _ble.requestDeviceChecked(topic, value);
    final id = int.tryParse(event.requestId ?? '');
    if (event.topic != topic || id == null || id < 1 || id > 65535) {
      throw const FormatException('Uncorrelated settings reply');
    }
    final reply = SettingsReply.parse(event.value);
    if ((topic == settingsReadTopic &&
            reply.result != 'snapshot' &&
            reply.result != 'invalid') ||
        (topic == settingsSetTopic && reply.result == 'snapshot')) {
      throw const FormatException('Unexpected settings result');
    }
    return reply;
  }

  @override
  void dispose() {
    for (final source in _sources) {
      source.removeListener(notifyListeners);
    }
    super.dispose();
  }
}
