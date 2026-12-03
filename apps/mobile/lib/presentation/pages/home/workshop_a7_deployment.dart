import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';

import 'local_sdk_workshop_runtime.dart';

const _workshopImage = String.fromEnvironment('CRABIT_WORKSHOP_SDK_IMAGE');
const _workshopPython = String.fromEnvironment('CRABIT_WORKSHOP_PYTHON');

const a7Target = 'stm32-watch-a7';
const a7Layout = 'stm32-a7-three-page-v3';
const a7ArtifactName = 'artifact.json';
const a7ElfName = 'crabit_st_a7_update.elf';
const a7BuildReceiptName = 'build-receipt.json';
const a7SnapshotManifestName = 'snapshot.json';
const a7WriteDirectoryName = 'a7-write';
const a7AttemptName = 'attempt.json';
const a7WriteReceiptName = 'receipt.jsonl';
const a7VerifyAttemptName = 'verify-attempt.json';
const a7VerifyResultName = 'verify-result.json';
const a7OperationLockName = 'a7-operation.lock';

/// Offline checks are bounded. The real writer and verify-app are never given
/// a timeout and are never killed by this controller.
const a7OfflineTimeout = Duration(seconds: 45);

final _digest64 = RegExp(r'^[0-9a-f]{64}$');
final _appIdPattern = RegExp(r'^[a-z][a-z0-9_-]{0,47}$');
final _buildIdPattern = RegExp(r'^[0-9a-f]{32}$');
final _serialPattern = RegExp(r'^[0-9A-F]{12}$');
final _portPattern = RegExp(r'^COM[1-9][0-9]*$');

class WorkshopA7Exception implements Exception {
  const WorkshopA7Exception(this.message);

  final String message;

  @override
  String toString() => message;
}

class WorkshopA7ProcessResult {
  const WorkshopA7ProcessResult({
    required this.exitCode,
    required this.stdout,
    required this.stderr,
  });

  final int exitCode;
  final String stdout;
  final String stderr;
}

/// A narrow process boundary. Tests must use a fake implementation and never
/// invoke a real programmer or serial device.
///
/// [timeout] is only ever supplied for the offline, non-executing check. The A7
/// writer and verify-app deliberately run without a timer or kill.
///
/// Contract: [WorkshopA7Exception] may only be thrown before the child process
/// starts (for example, Python could not be located or `Process.start` was
/// refused). Any failure after start must be reported as a result, so the
/// controller can keep the global blocker instead of releasing it.
abstract class WorkshopA7ProcessRunner {
  Future<WorkshopA7ProcessResult> run(
    List<String> arguments, {
    required String workingDirectory,
    Duration? timeout,
  });
}

class WorkshopA7WindowsProcessRunner implements WorkshopA7ProcessRunner {
  WorkshopA7WindowsProcessRunner({
    String? pythonExecutable,
    String runtimeRoot = '',
    bool Function()? isWindows,
  })  : _pythonExecutable = pythonExecutable,
        _runtimeRoot = runtimeRoot,
        _isWindows = isWindows ?? (() => Platform.isWindows);

  final String? _pythonExecutable;
  final String _runtimeRoot;
  final bool Function() _isWindows;

  @override
  Future<WorkshopA7ProcessResult> run(
    List<String> arguments, {
    required String workingDirectory,
    Duration? timeout,
  }) async {
    if (!_isWindows()) {
      throw const WorkshopA7Exception('A7 写入只支持 Windows 原生 Python。');
    }
    final python = locatePython();
    final Process process;
    try {
      process = await Process.start(
        python,
        arguments,
        workingDirectory: workingDirectory,
        runInShell: false,
      );
    } on ProcessException catch (error) {
      throw WorkshopA7Exception('无法启动 Python：${error.message}');
    }
    final stdout = _tail(process.stdout).catchError((_) => '');
    final stderr = _tail(process.stderr).catchError((_) => '');
    final int exitCode;
    if (timeout == null) {
      // Never add a timer or kill to a real writer/verify process.
      exitCode = await process.exitCode;
    } else {
      try {
        exitCode = await process.exitCode.timeout(timeout);
      } on TimeoutException {
        // Offline-only path: terminate and reap a bounded process. This branch
        // is unreachable for the writer because it never receives a timeout.
        process.kill();
        try {
          await process.exitCode.timeout(const Duration(seconds: 5));
        } on TimeoutException {
          // Do not hang the UI forever waiting for a stuck child.
        }
        try {
          await Future.wait<String>(<Future<String>>[
            stdout,
            stderr,
          ]).timeout(const Duration(seconds: 5));
        } on TimeoutException {
          // Output is no longer needed once the offline check timed out.
        }
        throw WorkshopA7Exception(
          '离线检查超时（${timeout.inSeconds}s）；已终止该离线进程，未接触硬件。',
        );
      }
    }
    return WorkshopA7ProcessResult(
      exitCode: exitCode,
      stdout: await stdout,
      stderr: await stderr,
    );
  }

  @visibleForTesting
  String locatePython() {
    final configured = _pythonExecutable?.trim() ?? '';
    if (configured.isNotEmpty) {
      final file = File(configured).absolute;
      if (!file.path.toLowerCase().endsWith('.exe') ||
          !_isPlainFileSync(file.path)) {
        throw WorkshopA7Exception(
          'CRABIT_WORKSHOP_PYTHON 不是可用的 Windows Python .exe：${file.path}',
        );
      }
      return file.path;
    }
    if (_runtimeRoot.isNotEmpty) {
      final bundled = File.fromUri(
        Directory(_runtimeRoot).absolute.uri.resolve('python/python.exe'),
      );
      if (_isPlainFileSync(bundled.path)) return bundled.path;
    }
    final path = Platform.environment['PATH'] ?? '';
    for (final directory in path.split(Platform.isWindows ? ';' : ':')) {
      final candidate = directory.trim();
      if (candidate.isEmpty) continue;
      final file = File('$candidate${Platform.pathSeparator}python.exe');
      if (_isPlainFileSync(file.path)) return file.path;
    }
    throw const WorkshopA7Exception(
      '未找到 Windows Python。请设置 CRABIT_WORKSHOP_PYTHON 或把 python.exe 加入 PATH。',
    );
  }
}

Future<String> _tail(Stream<List<int>> stream) async {
  var tail = '';
  await for (final chunk in stream.transform(
    const Utf8Decoder(allowMalformed: true),
  )) {
    tail += chunk;
    if (tail.length > 200000) {
      tail = tail.substring(tail.length - 200000);
    }
  }
  return tail;
}

bool _isPlainFileSync(String path) =>
    FileSystemEntity.typeSync(path, followLinks: false) ==
    FileSystemEntityType.file;

Future<bool> _isPlainFile(String path) async =>
    await FileSystemEntity.type(path, followLinks: false) ==
    FileSystemEntityType.file;

Future<bool> _isPlainDirectory(String path) async =>
    await FileSystemEntity.type(path, followLinks: false) ==
    FileSystemEntityType.directory;

Future<bool> _pathPresent(String path) async =>
    await FileSystemEntity.type(path, followLinks: false) !=
    FileSystemEntityType.notFound;

bool _isDigest(String value) => _digest64.hasMatch(value);

String _join(String first, String second) =>
    '$first${Platform.pathSeparator}$second';

String _cleanWslPath(String value) =>
    value.replaceAll('\\', '/').replaceFirst(RegExp(r'/+$'), '');

bool _isWithin(String path, String root) {
  final a = path.replaceAll('/', '\\').toLowerCase();
  final b = root.replaceAll('/', '\\').toLowerCase();
  return a == b || a.startsWith('$b\\');
}

String _message(Object error) =>
    error is WorkshopA7Exception ? error.message : '$error';

Map<String, dynamic> _jsonObject(String text, String label) {
  try {
    final value = jsonDecode(text);
    if (value is Map<String, dynamic>) return value;
    if (value is Map) return value.cast<String, dynamic>();
  } on FormatException {
    // Fall through to the stable error below.
  }
  throw WorkshopA7Exception('$label 不是有效的 JSON 对象。');
}

/// Strict JSON object decoding for the enrollment document only. Dart's
/// [jsonDecode] silently keeps the last duplicate key, while the Python tool
/// rejects duplicates; this scoped parser mirrors that strictness without
/// adding dependencies or changing the CLI.
Map<String, dynamic> _strictJsonObject(String text, String label) {
  final value = _StrictJsonParser(text, label).parseDocument();
  if (value is! Map<String, dynamic>) {
    throw WorkshopA7Exception('$label 必须是 JSON 对象。');
  }
  return value;
}

class _StrictJsonParser {
  _StrictJsonParser(this.text, this.label);

  final String text;
  final String label;
  int _index = 0;

  Object? parseDocument() {
    final value = _parseValue();
    _skipWhitespace();
    if (_index != text.length) _fail('多余内容');
    return value;
  }

  Object? _parseValue() {
    _skipWhitespace();
    if (_index >= text.length) _fail('缺少值');
    final char = text[_index];
    switch (char) {
      case '{':
        return _parseObject();
      case '[':
        return _parseArray();
      case '"':
        return _parseString();
      case 't':
        return _parseLiteral('true', true);
      case 'f':
        return _parseLiteral('false', false);
      case 'n':
        return _parseLiteral('null', null);
      default:
        if (char == '-' || _isDigitAt(_index)) return _parseNumber();
        _fail('非法值');
    }
  }

  Map<String, dynamic> _parseObject() {
    _index++;
    final result = <String, dynamic>{};
    _skipWhitespace();
    if (_peek('}')) {
      _index++;
      return result;
    }
    while (true) {
      _skipWhitespace();
      if (!_peek('"')) _fail('对象键必须是字符串');
      final key = _parseString();
      if (result.containsKey(key)) _fail('对象包含重复键');
      _skipWhitespace();
      if (!_peek(':')) _fail('缺少冒号');
      _index++;
      result[key] = _parseValue();
      _skipWhitespace();
      if (_peek(',')) {
        _index++;
        continue;
      }
      if (_peek('}')) {
        _index++;
        return result;
      }
      _fail('对象缺少逗号或右花括号');
    }
  }

  List<dynamic> _parseArray() {
    _index++;
    final result = <dynamic>[];
    _skipWhitespace();
    if (_peek(']')) {
      _index++;
      return result;
    }
    while (true) {
      result.add(_parseValue());
      _skipWhitespace();
      if (_peek(',')) {
        _index++;
        continue;
      }
      if (_peek(']')) {
        _index++;
        return result;
      }
      _fail('数组缺少逗号或右方括号');
    }
  }

  String _parseString() {
    _index++;
    final buffer = StringBuffer();
    while (true) {
      if (_index >= text.length) _fail('字符串未结束');
      final code = text.codeUnitAt(_index++);
      if (code == 0x22) return buffer.toString();
      if (code == 0x5C) {
        if (_index >= text.length) _fail('转义未结束');
        final escape = text[_index++];
        switch (escape) {
          case '"':
            buffer.write('"');
            break;
          case r'\':
            buffer.write(r'\');
            break;
          case '/':
            buffer.write('/');
            break;
          case 'b':
            buffer.write('\b');
            break;
          case 'f':
            buffer.write('\f');
            break;
          case 'n':
            buffer.write('\n');
            break;
          case 'r':
            buffer.write('\r');
            break;
          case 't':
            buffer.write('\t');
            break;
          case 'u':
            if (_index + 4 > text.length) _fail('Unicode 转义不完整');
            final hex = text.substring(_index, _index + 4);
            final value = int.tryParse(hex, radix: 16);
            if (value == null) _fail('Unicode 转义非法');
            _index += 4;
            buffer.writeCharCode(value);
            break;
          default:
            _fail('非法转义');
        }
        continue;
      }
      if (code < 0x20) _fail('字符串含未转义控制字符');
      buffer.writeCharCode(code);
    }
  }

  num _parseNumber() {
    final start = _index;
    if (_peek('-')) _index++;
    if (_peek('0')) {
      _index++;
      if (_isDigitAt(_index)) _fail('数字不能有前导零');
    } else {
      if (!_isDigitAt(_index)) _fail('数字非法');
      while (_isDigitAt(_index)) {
        _index++;
      }
    }
    var isInteger = true;
    if (_peek('.')) {
      isInteger = false;
      _index++;
      if (!_isDigitAt(_index)) _fail('小数缺少数字');
      while (_isDigitAt(_index)) {
        _index++;
      }
    }
    if (_peek('e') || _peek('E')) {
      isInteger = false;
      _index++;
      if (_peek('+') || _peek('-')) _index++;
      if (!_isDigitAt(_index)) _fail('指数缺少数字');
      while (_isDigitAt(_index)) {
        _index++;
      }
    }
    final token = text.substring(start, _index);
    final value = isInteger ? int.tryParse(token) : double.tryParse(token);
    if (value == null) _fail('数字超出范围');
    return value;
  }

  Object? _parseLiteral(String literal, Object? value) {
    if (!text.startsWith(literal, _index)) _fail('非法字面量');
    _index += literal.length;
    return value;
  }

  bool _isDigitAt(int index) =>
      index < text.length && _isDigit(text.codeUnitAt(index));

  static bool _isDigit(int code) => code >= 0x30 && code <= 0x39;

  bool _peek(String char) => _index < text.length && text[_index] == char;

  void _skipWhitespace() {
    while (_index < text.length) {
      final code = text.codeUnitAt(_index);
      if (code != 0x20 && code != 0x09 && code != 0x0A && code != 0x0D) return;
      _index++;
    }
  }

  Never _fail(String reason) =>
      throw WorkshopA7Exception('$label JSON 无效：$reason。');
}

String _defaultOperationLockPath() {
  final local = (Platform.environment['LOCALAPPDATA'] ?? '').trim();
  final profile = (Platform.environment['USERPROFILE'] ?? '').trim();
  final base = local.isNotEmpty
      ? local
      : (profile.isNotEmpty ? _join(profile, _join('AppData', 'Local')) : '');
  if (base.isEmpty) {
    throw const WorkshopA7Exception('无法确定本机用户本地目录，不能安全串行化 A7 硬件操作。');
  }
  return _join(
    base,
    _join('Crabit', _join('SdkWorkshop', a7OperationLockName)),
  );
}

/// The one global, machine-user hardware-operation lock used across Flutter
/// windows and workshop version directories.
///
/// The existing external Python tool is outside this lock; this only serializes
/// the GUI-owned writer and verify-app. A lock file left behind by a crash or an
/// ambiguous write is intentionally a persistent blocker. Recovery is a manual,
/// supervised action: confirm the watch state with the operator and then delete
/// [path] by hand. There is no UI bypass and no automatic deletion.
class _A7OperationLock {
  _A7OperationLock._(this.file, this._metadata);

  final File file;
  final Map<String, Object?> _metadata;

  String get path => file.path;

  static String blockedMessage(String path) => '检测到全局 A7 硬件操作锁：$path\n'
      '这可能表示另一个工坊窗口正在写入/验证，或上次操作崩溃、结果未知而留下的阻断。\n'
      '不要自动删除，也不要在 UI 中绕过。请人工监督确认手表状态后，再手动删除该锁文件。';

  static Future<_A7OperationLock> acquire({
    required String path,
    required String kind,
    required String versionPath,
    required DateTime Function() now,
    String? serial,
  }) async {
    final file = File(path);
    try {
      await file.parent.create(recursive: true);
    } on FileSystemException catch (error) {
      throw WorkshopA7Exception('无法创建全局 A7 锁目录：${error.message}');
    }
    try {
      await file.create(exclusive: true);
    } on FileSystemException {
      throw WorkshopA7Exception(blockedMessage(path));
    }
    final metadata = <String, Object?>{
      'schema_version': 1,
      'kind': kind,
      'state': 'active',
      'version_path': versionPath,
      'serial': serial,
      'pid': pid,
      'created_at': now().toUtc().toIso8601String(),
    };
    try {
      await file.writeAsString('${jsonEncode(metadata)}\n', flush: true);
    } catch (error) {
      try {
        await file.delete();
      } on FileSystemException {
        // Leave nothing else to do; the failed lock still blocks safely.
      }
      throw WorkshopA7Exception('无法初始化全局 A7 锁：$error');
    }
    return _A7OperationLock._(file, metadata);
  }

  Future<void> markBlocked(String reason) async {
    try {
      await file.writeAsString(
        '${jsonEncode(<String, Object?>{
              ..._metadata,
              'state': 'blocked',
              'reason': reason,
              'blocked_at': DateTime.now().toUtc().toIso8601String()
            })}\n',
        flush: true,
      );
    } on FileSystemException {
      // The original lock file still blocks; that is the safe outcome.
    }
  }

  Future<void> release() async {
    try {
      if (await _isPlainFile(file.path)) {
        await file.delete();
      }
    } on FileSystemException {
      // Keep the blocker rather than pretend it was released.
    }
  }
}

class _DigestSink implements Sink<Digest> {
  Digest? value;

  @override
  void add(Digest digest) => value = digest;

  @override
  void close() {}
}

/// The exact immutable data the user confirms. Its digest binds the snapshot,
/// export files and all metadata shown in the confirmation dialog.
class WorkshopA7Plan {
  WorkshopA7Plan({
    required this.versionPath,
    required this.snapshotPath,
    required this.exportPath,
    required this.buildReceiptPath,
    required this.artifactPath,
    required this.elfPath,
    required this.snapshotDigest,
    required this.sdkImageId,
    required this.artifactSha256,
    required this.buildReceiptSha256,
    required this.elfSha256,
    required this.appId,
    required this.buildId,
    required this.payloadBytes,
    required this.capacityBytes,
    required this.spareRawBytes,
  });

  final String versionPath;
  final String snapshotPath;
  final String exportPath;
  final String buildReceiptPath;
  final String artifactPath;
  final String elfPath;
  final String snapshotDigest;
  final String sdkImageId;
  final String artifactSha256;
  final String buildReceiptSha256;
  final String elfSha256;
  final String appId;
  final String buildId;
  final int payloadBytes;
  final int capacityBytes;
  final int spareRawBytes;

  String get label => snapshotDigest.substring(0, 12);

  late final String digest = sha256
      .convert(
        utf8.encode(
          jsonEncode(<String, Object?>{
            'schema_version': 1,
            'version_path': versionPath,
            'snapshot_path': snapshotPath,
            'export_path': exportPath,
            'build_receipt_path': buildReceiptPath,
            'artifact_path': artifactPath,
            'elf_path': elfPath,
            'snapshot_digest': snapshotDigest,
            'sdk_image_id': sdkImageId,
            'artifact_sha256': artifactSha256,
            'build_receipt_sha256': buildReceiptSha256,
            'elf_sha256': elfSha256,
            'app_id': appId,
            'build_id': buildId,
            'payload_bytes': payloadBytes,
            'capacity_bytes': capacityBytes,
            'spare_raw_bytes': spareRawBytes,
          }),
        ),
      )
      .toString();
}

/// Distinguishes a genuine offline CLI pass from a restored terminal attempt
/// whose fixed files still match. A restored attempt is never described as an
/// offline pass and never enables another write.
enum WorkshopA7InspectionSource {
  offlineCliPass,
  archiveChecked,
  restoredAttempt
}

class WorkshopA7Inspection {
  const WorkshopA7Inspection({
    required this.plan,
    required this.layout,
    required this.offlineSummary,
    required this.source,
    this.restoredFilesMatch = false,
  });

  final WorkshopA7Plan plan;
  final String layout;
  final String offlineSummary;
  final WorkshopA7InspectionSource source;
  final bool restoredFilesMatch;

  bool get isOfflineCliPass =>
      source == WorkshopA7InspectionSource.offlineCliPass;

  bool get isReadyForWrite =>
      isOfflineCliPass || source == WorkshopA7InspectionSource.archiveChecked;
}

enum WorkshopA7WriteStatus { succeeded, failed, outcomeUnknown }

class WorkshopA7WriteOutcome {
  const WorkshopA7WriteOutcome({
    required this.status,
    required this.message,
    required this.receiptPath,
    required this.attemptPath,
    this.exitCode,
    this.stdoutTail,
    this.deploymentStatus,
  });

  final WorkshopA7WriteStatus status;
  final String message;
  final String receiptPath;
  final String attemptPath;
  final int? exitCode;
  final String? stdoutTail;
  final String? deploymentStatus;

  bool get succeeded => status == WorkshopA7WriteStatus.succeeded;
  bool get unknown => status == WorkshopA7WriteStatus.outcomeUnknown;
}

class WorkshopA7VerifyOutcome {
  const WorkshopA7VerifyOutcome({
    required this.verified,
    required this.message,
    required this.resultPath,
    this.exitCode,
    this.stdoutTail,
  });

  final bool verified;
  final String message;
  final String resultPath;
  final int? exitCode;
  final String? stdoutTail;
}

class WorkshopA7Attempt {
  const WorkshopA7Attempt({
    required this.recordPath,
    required this.writeDirectory,
    required this.receiptPath,
    required this.status,
    this.planDigest,
    this.versionPath,
    this.snapshotDigest,
    this.sdkImageId,
    this.artifactSha256,
    this.elfSha256,
    this.appId,
    this.buildId,
    this.serial,
    this.enrollmentSha256,
    this.updateProtocol,
    this.createdAt,
    this.exitCode,
    this.writeSucceeded,
    this.message,
    this.verifyAttempted = false,
    this.verifySucceeded,
    this.malformed = false,
  });

  final String recordPath;
  final String writeDirectory;
  final String receiptPath;
  final String status;
  final String? planDigest;
  final String? versionPath;
  final String? snapshotDigest;
  final String? sdkImageId;
  final String? artifactSha256;
  final String? elfSha256;
  final String? appId;
  final String? buildId;
  final String? serial;
  final String? enrollmentSha256;
  final int? updateProtocol;
  final String? createdAt;
  final int? exitCode;
  final bool? writeSucceeded;
  final String? message;
  final bool verifyAttempted;
  final bool? verifySucceeded;

  /// A terminal record that cannot be trusted as evidence. It still blocks a
  /// new write and never enables verify-app.
  final bool malformed;

  bool get canEnableVerify =>
      !malformed &&
      writeSucceeded == true &&
      planDigest != null &&
      _isDigest(planDigest!) &&
      serial != null &&
      _serialPattern.hasMatch(serial!) &&
      _hasTargetBinding;

  bool get _hasTargetBinding => updateProtocol == 1
      ? enrollmentSha256 == null
      : updateProtocol == null &&
          enrollmentSha256 != null &&
          _isDigest(enrollmentSha256!);

  Map<String, Object?> toJson() => <String, Object?>{
        'schema_version': 1,
        'status': status,
        'plan_digest': planDigest,
        'version_path': versionPath,
        'snapshot_digest': snapshotDigest,
        'sdk_image_id': sdkImageId,
        'artifact_sha256': artifactSha256,
        'elf_sha256': elfSha256,
        'app_id': appId,
        'build_id': buildId,
        'serial': serial,
        'enrollment_sha256': enrollmentSha256,
        if (updateProtocol != null) 'update_protocol': updateProtocol,
        'created_at': createdAt,
        'exit_code': exitCode,
        'write_succeeded': writeSucceeded,
        'message': message,
        'receipt': receiptPath,
        'verify_attempted': verifyAttempted,
        'verify_succeeded': verifySucceeded,
      };

  WorkshopA7Attempt asMalformed([String? reason]) => WorkshopA7Attempt(
        recordPath: recordPath,
        writeDirectory: writeDirectory,
        receiptPath: receiptPath,
        status: 'malformed',
        planDigest: planDigest,
        versionPath: versionPath,
        snapshotDigest: snapshotDigest,
        sdkImageId: sdkImageId,
        artifactSha256: artifactSha256,
        elfSha256: elfSha256,
        appId: appId,
        buildId: buildId,
        serial: serial,
        enrollmentSha256: enrollmentSha256,
        updateProtocol: updateProtocol,
        createdAt: createdAt,
        exitCode: exitCode,
        writeSucceeded: null,
        message: reason ?? message ?? '写入尝试记录格式无效；按未知/阻断处理。',
        verifyAttempted: true,
        verifySucceeded: null,
        malformed: true,
      );

  static WorkshopA7Attempt load({
    required Map<String, dynamic>? document,
    required String recordPath,
    required String writeDirectory,
    required String receiptPath,
    required bool verifyAttempted,
  }) {
    final json = document;
    var malformed = json == null;
    if (json != null && json['schema_version'] != 1) malformed = true;

    String? readString(String key) {
      final value = json?[key];
      if (value == null) return null;
      if (value is String) return value;
      malformed = true;
      return null;
    }

    int? readInt(String key) {
      final value = json?[key];
      if (value == null) return null;
      if (value is int) return value;
      malformed = true;
      return null;
    }

    bool? readBool(String key) {
      final value = json?[key];
      if (value == null) return null;
      if (value is bool) return value;
      malformed = true;
      return null;
    }

    final status = readString('status') ?? '';
    if (status.isEmpty) malformed = true;
    final attempt = WorkshopA7Attempt(
      recordPath: recordPath,
      writeDirectory: writeDirectory,
      receiptPath: receiptPath,
      status: status.isEmpty ? 'malformed' : status,
      planDigest: readString('plan_digest'),
      versionPath: readString('version_path'),
      snapshotDigest: readString('snapshot_digest'),
      sdkImageId: readString('sdk_image_id'),
      artifactSha256: readString('artifact_sha256'),
      elfSha256: readString('elf_sha256'),
      appId: readString('app_id'),
      buildId: readString('build_id'),
      serial: readString('serial'),
      enrollmentSha256: readString('enrollment_sha256'),
      updateProtocol: readInt('update_protocol'),
      createdAt: readString('created_at'),
      exitCode: readInt('exit_code'),
      writeSucceeded: readBool('write_succeeded'),
      message: readString('message'),
      verifyAttempted:
          verifyAttempted || (readBool('verify_attempted') ?? false),
      verifySucceeded: readBool('verify_succeeded'),
      malformed: malformed,
    );
    if (!malformed && attempt.writeSucceeded == true) {
      final valid = attempt.planDigest != null &&
          _isDigest(attempt.planDigest!) &&
          attempt.snapshotDigest != null &&
          _isDigest(attempt.snapshotDigest!) &&
          attempt.sdkImageId != null &&
          attempt.elfSha256 != null &&
          _isDigest(attempt.elfSha256!) &&
          attempt.artifactSha256 != null &&
          _isDigest(attempt.artifactSha256!) &&
          attempt.serial != null &&
          _serialPattern.hasMatch(attempt.serial!) &&
          attempt._hasTargetBinding;
      if (!valid) {
        return attempt.asMalformed('成功写入记录缺少可核对的固定身份字段。');
      }
    }
    return malformed ? attempt.asMalformed('写入尝试记录格式无效；按未知/阻断处理。') : attempt;
  }
}

class _WriteReceiptEvidence {
  const _WriteReceiptEvidence({
    required this.readable,
    required this.stopped,
    required this.writesAttempted,
    required this.sawGatedCommand,
    this.sawCdcReturned = false,
    this.cdcSerial,
  });

  final bool readable;
  final bool stopped;
  final int? writesAttempted;
  final bool sawGatedCommand;
  final bool sawCdcReturned;
  final String? cdcSerial;

  bool get reliableZeroWriteStop =>
      readable && stopped && writesAttempted == 0 && !sawGatedCommand;
}

class _WriteClassification {
  const _WriteClassification({
    required this.status,
    required this.message,
    required this.deploymentStatus,
    required this.stdoutTail,
  });

  final WorkshopA7WriteStatus status;
  final String message;
  final String? deploymentStatus;
  final String stdoutTail;

  bool get keepLock => status == WorkshopA7WriteStatus.outcomeUnknown;
}

/// Drives one version's offline inspection, one terminal A7 write attempt and
/// an optional one-shot `verify-app`.
///
/// Serialization happens before the first `await` in every public operation.
/// A single machine-user lock file serializes the writer and verify-app across
/// Flutter windows and workshop version directories. The real writer and verify
/// processes have no timeout and are never killed by the UI. `requestClose()`
/// only prevents a still-preflighting operation from spawning; it never cancels
/// a running writer.
///
/// The page close hook must not kill the Python writer or imply it stopped.
/// `operationActive` is synchronous for the close hook. The terminal
/// `a7-write/attempt.json` is persisted before the process is spawned, so a
/// crash or restart still blocks another write. The CLI JSONL receipt is never
/// moved or deleted by this controller.
class WorkshopA7DeploymentController extends ChangeNotifier {
  WorkshopA7DeploymentController({
    required this.version,
    required String repositoryRoot,
    String? sdkImageId,
    String? pythonExecutable,
    WorkshopA7ProcessRunner? processRunner,
    bool Function()? isWindows,
    DateTime Function()? now,
    String? operationLockPath,
    String? provisionedEnrollmentPath,
    String? provisionedEnrollmentSha256,
    this.usesUpdateProtocol = true,
  })  : _repositoryRoot = repositoryRoot,
        _sdkImageId = (sdkImageId ?? _workshopImage).trim(),
        _pythonExecutable = (pythonExecutable ?? _workshopPython).trim().isEmpty
            ? null
            : (pythonExecutable ?? _workshopPython).trim(),
        _processRunner = processRunner,
        _isWindows = isWindows ?? (() => Platform.isWindows),
        _now = now ?? DateTime.now,
        _provisionedPath = (provisionedEnrollmentPath ??
                Platform.environment['CRABIT_WORKSHOP_A7_ENROLLMENT'] ??
                '')
            .trim(),
        _provisionedPin = (provisionedEnrollmentSha256 ??
                Platform.environment['CRABIT_WORKSHOP_A7_ENROLLMENT_SHA256'] ??
                '')
            .trim(),
        _operationLockPathOverride =
            (operationLockPath ?? '').trim().isEmpty ? null : operationLockPath;

  final WorkshopVersion version;
  final String _repositoryRoot;
  final String _sdkImageId;
  final String? _pythonExecutable;
  final WorkshopA7ProcessRunner? _processRunner;
  final bool Function() _isWindows;
  final DateTime Function() _now;
  final String? _operationLockPathOverride;
  final String _provisionedPath;
  final String _provisionedPin;
  final bool usesUpdateProtocol;

  /// Presence only. The signed-off device record is checked on every write.
  bool get hasProvisionedEnrollment =>
      _provisionedPath.isNotEmpty && _isDigest(_provisionedPin);

  WorkshopA7Inspection? _inspection;
  WorkshopA7Attempt? _attempt;
  WorkshopA7WriteOutcome? _writeOutcome;
  WorkshopA7VerifyOutcome? _verifyOutcome;
  String? _error;
  bool _inspecting = false;
  bool _writeReserved = false;
  bool _writePreparing = false;
  bool _writeCommitted = false;
  bool _writerRunning = false;
  bool _verifyReserved = false;
  bool _verifyPreparing = false;
  bool _verifyCommitted = false;
  bool _verifying = false;
  bool _closingRequested = false;
  bool _preflightAborted = false;
  _A7OperationLock? _lock;
  int _stateEpoch = 0;

  WorkshopA7Inspection? get inspection => _inspection;
  WorkshopA7Attempt? get attempt => _attempt;
  WorkshopA7WriteOutcome? get writeOutcome => _writeOutcome;
  WorkshopA7VerifyOutcome? get verifyOutcome => _verifyOutcome;
  String? get error => _error;
  bool get inspecting => _inspecting;

  /// True for the whole write operation, including offline preflight. Keep this
  /// synchronous: a close hook can read it without awaiting the writer.
  bool get writeInProgress => _writeReserved;
  bool get writePreparing => _writePreparing;

  /// True after the synchronous logical commit boundary, immediately before the
  /// terminal record may be created. From here on a window-close request can no
  /// longer return this operation to "preflight not started".
  bool get writeCommitted => _writeCommitted;
  bool get writerRunning => _writerRunning;

  /// True for the whole verify operation, including preflight.
  bool get verifyInProgress => _verifyReserved;
  bool get verifyPreparing => _verifyPreparing;
  bool get verifyCommitted => _verifyCommitted;
  bool get verifying => _verifying;

  bool get operationActive => inspecting || writeInProgress || verifyInProgress;
  bool get hardwareOperationActive => writeInProgress || verifyInProgress;

  /// Defined by the same overridable getters used by the UI and tests.
  String get operationLockPath =>
      _operationLockPathOverride ?? _defaultOperationLockPath();

  bool get readyToWrite =>
      _inspection?.isReadyForWrite == true &&
      _attempt == null &&
      !operationActive;

  bool get canVerify {
    final attempt = _attempt;
    final plan = _inspection?.plan;
    return !operationActive &&
        attempt != null &&
        attempt.canEnableVerify &&
        attempt.verifyAttempted != true &&
        plan != null &&
        attempt.planDigest == plan.digest;
  }

  bool _disposed = false;

  @override
  void dispose() {
    _disposed = true;
    super.dispose();
  }

  void _notifyListeners() {
    if (!_disposed) notifyListeners();
  }

  /// Synchronous close signal for a real page close. A preflight that is still
  /// awaiting checks this before creating an attempt/marker or spawning. It
  /// never kills a writer, and it is intentionally not cleared: the page is
  /// being disposed.
  void requestClose() {
    _closingRequested = true;
  }

  /// Transient close signal for a normal window-exit request while an operation
  /// is still in preflight. A running writer/verify is never affected. The flag
  /// is cleared when the operation settles, so a cancelled exit does not poison
  /// later operations.
  void requestPreflightAbort() {
    if (!operationActive || _writerRunning || _verifying) return;
    _preflightAborted = true;
  }

  void _throwIfPreflightAborted(String action) {
    if (_closingRequested) {
      throw WorkshopA7Exception('窗口正在关闭；已取消$action，未提交硬件操作。');
    }
    if (_preflightAborted) {
      throw WorkshopA7Exception(
        '窗口关闭请求已取消$action；未提交硬件操作。',
      );
    }
  }

  String get writeDirectory => _join(_versionPath(), a7WriteDirectoryName);
  String get attemptPath => _join(writeDirectory, a7AttemptName);
  String get receiptPath => _join(writeDirectory, a7WriteReceiptName);

  Future<WorkshopA7Inspection> inspect() async {
    if (operationActive) {
      throw const WorkshopA7Exception('当前已有操作在进行，请等待它结束。');
    }
    _preflightAborted = false;
    _inspecting = true;
    final generation = ++_stateEpoch;
    _error = null;
    _notifyListeners();
    try {
      _requireWindows();
      final existing = await _readAttemptIfPresent();
      _throwIfPreflightAborted('检查');
      if (existing != null) {
        if (!_stillCurrent(generation)) {
          throw const WorkshopA7Exception('离线检查已被更新的操作取代。');
        }
        _attempt = existing;
        // Try to bind the accepted plan to the restored terminal record. Never
        // call this an offline pass, and never enable another write.
        _inspection = null;
        try {
          final plan = await _inspectSnapshotAndExport();
          if (plan.digest == existing.planDigest && !existing.malformed) {
            _inspection = WorkshopA7Inspection(
              plan: plan,
              layout: a7Layout,
              offlineSummary: '已恢复写入记录；固定文件仍与记录匹配，未重新运行离线 CLI。',
              source: WorkshopA7InspectionSource.restoredAttempt,
              restoredFilesMatch: true,
            );
          }
        } catch (_) {
          // Changed files cannot be verified either; the terminal record still
          // blocks a new write.
        }
        throw WorkshopA7Exception(
          existing.malformed
              ? '该版本已有无法核对的写入尝试记录。不提供重试或删除；请保留记录与 CLI 回执。'
              : '该版本已有写入尝试记录。为安全起见不提供重试或删除；请保留记录与 CLI 回执。',
        );
      }
      final plan = await _inspectSnapshotAndExport();
      _throwIfPreflightAborted('检查');
      final archived = version.archivedBuild != null;
      final offline = archived
          ? 'Docker 已保存并校验本版本。点击烧录时会重新校验固件和写入范围。'
          : await _runOfflineCheck(plan);
      _throwIfPreflightAborted('检查');
      if (!_stillCurrent(generation)) {
        throw const WorkshopA7Exception('离线检查已被更新的操作取代。');
      }
      final inspection = WorkshopA7Inspection(
        plan: plan,
        layout: a7Layout,
        offlineSummary: offline,
        source: archived
            ? WorkshopA7InspectionSource.archiveChecked
            : WorkshopA7InspectionSource.offlineCliPass,
      );
      _inspection = inspection;
      // Do not clear a terminal outcome here: an older inspection must never
      // erase newer write/verify evidence.
      return inspection;
    } catch (error) {
      _error = _message(error);
      rethrow;
    } finally {
      _inspecting = false;
      _preflightAborted = false;
      _notifyListeners();
    }
  }

  Future<WorkshopA7WriteOutcome> write({
    required WorkshopA7Plan confirmedPlan,
    String? serial,
    String? enrollmentPath,
    String? enrollmentSha256,
    required bool acknowledgeNoRollback,
    required bool acknowledgeCurrentVersion,
  }) async {
    if (!_isWindows()) {
      throw const WorkshopA7Exception('A7 写入只支持 Windows 原生 Python。');
    }
    if (!acknowledgeNoRollback || !acknowledgeCurrentVersion) {
      throw const WorkshopA7Exception('必须先确认没有自动回滚，并确认只写当前版本。');
    }
    if (serial != null && !_serialPattern.hasMatch(serial)) {
      throw const WorkshopA7Exception('序列号必须是精确的 12 位大写十六进制。');
    }
    final provisioned = enrollmentPath == null && enrollmentSha256 == null;
    if (usesUpdateProtocol && (!provisioned || serial != null)) {
      throw const WorkshopA7Exception('工坊自动识别手表，不接受手动设备参数。');
    }
    if (!usesUpdateProtocol && !provisioned && serial == null) {
      throw const WorkshopA7Exception('手动指定 Enrollment 时必须提供精确序列号。');
    }
    if (!usesUpdateProtocol && provisioned && !hasProvisionedEnrollment) {
      throw const WorkshopA7Exception('这台电脑没有可用的 A7 手表登记配置。');
    }
    final pin = provisioned ? _provisionedPin : enrollmentSha256 ?? '';
    if (!usesUpdateProtocol && !_isDigest(pin)) {
      throw const WorkshopA7Exception('Enrollment 必须是完整的小写 SHA-256。');
    }
    final enrollmentInput =
        provisioned ? _provisionedPath : (enrollmentPath ?? '').trim();
    if (!usesUpdateProtocol && enrollmentInput.isEmpty) {
      throw const WorkshopA7Exception('必须提供已签发的 enrollment JSON 文件。');
    }
    final plan = _inspection?.plan;
    if (plan == null) {
      throw const WorkshopA7Exception('请先完成当前版本的离线检查。');
    }
    if (plan.digest != confirmedPlan.digest) {
      throw const WorkshopA7Exception('确认的数据与当前离线检查不一致；请重新检查。');
    }
    if (_attempt != null) {
      throw const WorkshopA7Exception('该版本已有写入尝试记录；不提供重试或删除。');
    }
    // Reserve synchronously, before any await. This is the UI/service
    // serialization point for inspect/write/verify.
    if (operationActive) {
      throw const WorkshopA7Exception('已有检查、写入或验证操作在进行。');
    }
    _writeReserved = true;
    _writePreparing = true;
    _writeCommitted = false;
    _writerRunning = false;
    _preflightAborted = false;
    _error = null;
    _stateEpoch++;
    _notifyListeners();
    var keepLock = false;
    var blockedReason = '';
    var spawnAttempted = false;
    WorkshopA7Attempt? recoveryAttempt;
    Directory? flashStage;
    try {
      // Revalidate every exact input immediately before creating the terminal
      // attempt marker. Any change makes this confirmation stale.
      final fresh = await _inspectSnapshotAndExport();
      if (fresh.digest != confirmedPlan.digest) {
        throw const WorkshopA7Exception('构建产物在确认后发生变化；拒绝写入。');
      }
      _throwIfPreflightAborted('写入');
      flashStage = await _stageArchiveFiles(fresh);
      _throwIfPreflightAborted('写入');
      final artifactPath = _nativeArtifact(fresh, flashStage);
      await _runOfflineCheck(fresh, artifactPath: artifactPath);
      _throwIfPreflightAborted('写入');
      final enrollment = usesUpdateProtocol
          ? null
          : await _recheckEnrollment(enrollmentInput, pin, serial);
      _throwIfPreflightAborted('写入');
      if (await _pathPresent(writeDirectory)) {
        _attempt = await _readAttemptIfPresent();
        throw const WorkshopA7Exception('该版本已有写入尝试记录；不提供重试或删除。');
      }

      // Offline preflight passed. Only now take the cross-window lock.
      await _acquireOperationLock(
        kind: 'write',
        versionPath: fresh.versionPath,
        serial: enrollment?.serial,
      );
      _throwIfPreflightAborted('写入');
      // Another window may have created the per-version attempt while this
      // preflight was running, even though the global lock serializes writers.
      if (await _pathPresent(writeDirectory)) {
        _attempt = await _readAttemptIfPresent();
        throw const WorkshopA7Exception('该版本已有写入尝试记录；不提供重试或删除。');
      }
      if (version.archivedBuild != null) await _ensureArchiveJournal();
      final targetSerial = enrollment?.serial ??
          await _probeUpdateProtocol(fresh, artifactPath: artifactPath);

      final attempt = WorkshopA7Attempt(
        recordPath: attemptPath,
        writeDirectory: writeDirectory,
        receiptPath: receiptPath,
        status: 'spawn_pending',
        planDigest: fresh.digest,
        versionPath: fresh.versionPath,
        snapshotDigest: fresh.snapshotDigest,
        sdkImageId: fresh.sdkImageId,
        artifactSha256: fresh.artifactSha256,
        elfSha256: fresh.elfSha256,
        appId: fresh.appId,
        buildId: fresh.buildId,
        serial: targetSerial,
        enrollmentSha256: enrollment?.digest,
        updateProtocol: usesUpdateProtocol ? 1 : null,
        createdAt: _now().toUtc().toIso8601String(),
      );
      // Synchronous logical commit boundary, immediately before the marker may
      // be created. A close request after this point cannot turn the operation
      // back into "preflight, nothing started"; the writer is allowed to spawn
      // and finish, and it is never killed.
      _throwIfPreflightAborted('写入');
      _writeCommitted = true;
      await _createAttempt(attempt);
      _attempt = attempt;
      recoveryAttempt = attempt;

      _writePreparing = false;
      _writerRunning = true;
      _notifyListeners();

      final WorkshopA7ProcessResult result;
      try {
        final arguments = _writeArguments(
          fresh,
          targetSerial,
          enrollment?.path,
          enrollment?.digest,
          artifactPath: artifactPath,
        );
        spawnAttempted = true;
        result = await _runner.run(
          arguments,
          workingDirectory: _repositoryRoot,
        );
      } on WorkshopA7Exception catch (error) {
        // The runner contract: a typed refusal is raised before Process.start,
        // so provably no hardware operation started and this may release.
        spawnAttempted = false;
        _writerRunning = false;
        _writePreparing = false;
        final failed = _withAttempt(
          attempt,
          status: 'spawn_failed',
          writeSucceeded: false,
          message: error.message,
        );
        try {
          await _saveAttempt(failed);
        } catch (saveError) {
          _error = '写入进程未启动，且尝试记录更新失败：${_message(saveError)}';
        }
        _attempt = failed;
        _writeOutcome = WorkshopA7WriteOutcome(
          status: WorkshopA7WriteStatus.failed,
          message: '写入进程未启动：${error.message}',
          receiptPath: receiptPath,
          attemptPath: attemptPath,
        );
        return _writeOutcome!;
      }
      _writerRunning = false;
      _writeCommitted = false;

      // A hardware process may have run. Keep the lock by default and release
      // only after a trusted classification was durably written to the attempt
      // record. Classifier/save failures stay unknown and keep the blocker.
      keepLock = true;
      blockedReason = '写入进程已返回，但终态记录尚未保存；保留全局锁。';
      try {
        final classification =
            await _classifyWrite(result, fresh, targetSerial);
        final updated = _withAttempt(
          attempt,
          status: classification.keepLock
              ? 'writer_returned_unknown'
              : 'writer_returned',
          exitCode: result.exitCode,
          writeSucceeded:
              classification.status == WorkshopA7WriteStatus.succeeded,
          message: classification.message,
        );
        await _saveAttempt(updated);
        _attempt = updated;
        keepLock = classification.keepLock;
        blockedReason = classification.message;
        _writeOutcome = WorkshopA7WriteOutcome(
          status: classification.status,
          message: classification.message,
          receiptPath: receiptPath,
          attemptPath: attemptPath,
          exitCode: result.exitCode,
          stdoutTail: classification.stdoutTail,
          deploymentStatus: classification.deploymentStatus,
        );
        return _writeOutcome!;
      } catch (error) {
        keepLock = true;
        blockedReason = '写入已返回，但结果核对或终态记录保存失败：${_message(error)}';
        _error = blockedReason;
        final unknown = _withAttempt(
          attempt,
          status: 'writer_returned_unknown',
          exitCode: result.exitCode,
          writeSucceeded: false,
          message: '写入进程已返回，但结果无法可信核对或持久化；按未知处理。',
        );
        _attempt = unknown;
        try {
          // Best effort only: the retained lock is the durable blocker.
          await _saveAttempt(unknown);
        } catch (_) {
          // Ignore: never release on uncertainty.
        }
        _writeOutcome = WorkshopA7WriteOutcome(
          status: WorkshopA7WriteStatus.outcomeUnknown,
          message: blockedReason,
          receiptPath: receiptPath,
          attemptPath: attemptPath,
          exitCode: result.exitCode,
          stdoutTail: _short(result.stdout),
        );
        return _writeOutcome!;
      }
    } on WorkshopA7Exception catch (error) {
      _error = _message(error);
      rethrow;
    } catch (error) {
      _error = _message(error);
      if (spawnAttempted) {
        keepLock = true;
        blockedReason = '写入进程可能已启动，但控制器异常：${_message(error)}';
        final attempt = recoveryAttempt;
        if (attempt != null) {
          final unknown = _withAttempt(
            attempt,
            status: 'writer_returned_unknown',
            writeSucceeded: false,
            message: blockedReason,
          );
          _attempt = unknown;
          try {
            await _saveAttempt(unknown);
          } catch (_) {
            // Best effort only; the retained lock blocks the next operation.
          }
        }
      }
      rethrow;
    } finally {
      _writerRunning = false;
      _writePreparing = false;
      _writeCommitted = false;
      _preflightAborted = false;
      // Keep the operation reserved until the lock is provably released or
      // marked as a blocker, so the host cannot exit mid-release.
      await _cleanupFlashStage(flashStage);
      await _finishLock(keepLock: keepLock, reason: blockedReason);
      _writeReserved = false;
      _notifyListeners();
    }
  }

  Future<WorkshopA7VerifyOutcome> verifyApp({required String port}) async {
    if (!_isWindows()) {
      throw const WorkshopA7Exception('verify-app 只支持 Windows 原生 Python。');
    }
    if (!_portPattern.hasMatch(port)) {
      throw const WorkshopA7Exception('请给出精确的 COM 端口，例如 COM7。');
    }
    if (operationActive) {
      throw const WorkshopA7Exception('已有检查、写入或验证操作在进行。');
    }
    final plan = _inspection?.plan;
    if (plan == null) {
      throw const WorkshopA7Exception('请先完成当前版本的离线检查并恢复写入记录。');
    }
    final attempt = _attempt;
    if (attempt == null) {
      throw const WorkshopA7Exception('请先恢复本版本的写入记录，再运行 verify-app。');
    }
    if (attempt.malformed) {
      throw const WorkshopA7Exception('写入尝试记录无法核对；不能运行 verify-app。');
    }
    if (attempt.writeSucceeded != true) {
      throw const WorkshopA7Exception('只有本版本写入成功后，才能单独运行 verify-app。');
    }
    if (attempt.verifyAttempted) {
      throw const WorkshopA7Exception('该写入已经执行过 verify-app；不自动重试。');
    }
    final serial = attempt.serial;
    if (serial == null || !_serialPattern.hasMatch(serial)) {
      throw const WorkshopA7Exception('写入记录没有可用的精确序列号。');
    }
    if (attempt.planDigest != plan.digest) {
      throw const WorkshopA7Exception('当前构建产物与成功写入时的记录不一致。');
    }

    // Busy covers the entire preflight, before the first await.
    _verifyReserved = true;
    _verifyPreparing = true;
    _verifyCommitted = false;
    _verifying = false;
    _preflightAborted = false;
    _error = null;
    _stateEpoch++;
    _notifyListeners();
    var spawnAttempted = false;
    var keepLock = false;
    var blockedReason = '';
    Directory? flashStage;
    try {
      final fresh = await _inspectSnapshotAndExport();
      if (fresh.digest != plan.digest) {
        throw const WorkshopA7Exception('当前构建产物与成功写入时的记录不一致。');
      }
      _throwIfPreflightAborted('verify-app');
      flashStage = await _stageArchiveFiles(fresh);
      _throwIfPreflightAborted('verify-app');
      final artifactPath = _nativeArtifact(fresh, flashStage);
      // The offline CLI check is bounded; the verify process itself is not.
      await _runOfflineCheck(fresh, artifactPath: artifactPath);
      _throwIfPreflightAborted('verify-app');
      await _acquireOperationLock(
        kind: 'verify',
        versionPath: fresh.versionPath,
        serial: serial,
      );
      _throwIfPreflightAborted('verify-app');
      // Re-read the terminal record under the lock. Another window may have
      // consumed the one-shot verify or changed the record.
      final persisted = await _readAttemptIfPresent();
      if (persisted == null ||
          persisted.malformed ||
          persisted.planDigest != fresh.digest ||
          persisted.recordPath != attempt.recordPath ||
          persisted.serial != serial ||
          persisted.writeSucceeded != true) {
        throw const WorkshopA7Exception('本版本写入记录已变化；verify 确认已失效。');
      }
      if (persisted.verifyAttempted) {
        throw const WorkshopA7Exception('该写入已经执行过 verify-app；不自动重试。');
      }
      _throwIfPreflightAborted('verify-app');
      // Logical commit boundary before the one-shot verify marker is created.
      _verifyCommitted = true;
      if (!await _createVerifyAttempt(persisted)) {
        throw const WorkshopA7Exception('verify-app 已经执行过；不自动重试。');
      }
      final marked = _withAttempt(
        persisted,
        verifyAttempted: true,
        status: 'verify_pending',
      );
      await _saveAttempt(marked);
      _attempt = marked;
      _verifyPreparing = false;
      _verifying = true;
      _notifyListeners();

      final WorkshopA7ProcessResult result;
      try {
        spawnAttempted = true;
        result = await _runner.run(<String>[
          _toolScript(),
          'verify-app',
          artifactPath,
          '--port',
          port,
          '--serial',
          serial,
        ], workingDirectory: _repositoryRoot);
      } on WorkshopA7Exception {
        // A typed runner refusal means the process did not start; release the
        // lock instead of leaving a false hardware blocker.
        spawnAttempted = false;
        rethrow;
      }
      _verifying = false;
      _verifyCommitted = false;

      final parsed = _parseLastJson(result.stdout);
      final verified = result.exitCode == 0 &&
          parsed != null &&
          parsed['ok'] == true &&
          parsed['app_verified'] == true &&
          parsed['target'] == a7Target &&
          parsed['app_id'] == fresh.appId &&
          parsed['build_id'] == fresh.buildId &&
          parsed['sha256'] == fresh.elfSha256 &&
          parsed['serial'] == serial;
      final message = verified
          ? 'verify-app 返回 app_verified:true：这是自动化运行构建证明，不是物理按键或屏幕验收。'
          : 'verify-app 未证明运行中的 App；不做自动重试。'
              '${parsed?['error'] is String ? '\n${parsed!['error']}' : ''}'
              '${result.stderr.trim().isEmpty ? '' : '\n${_short(result.stderr)}'}';
      final updated = _withAttempt(
        marked,
        status: 'verify_returned',
        verifyAttempted: true,
        verifySucceeded: verified,
        message: message,
      );
      try {
        // Durable terminal save is required before the lock may be released.
        await _saveAttempt(updated);
        await _saveVerifyResult(fresh, port, serial, result, verified, message);
      } catch (error) {
        keepLock = true;
        blockedReason = 'verify-app 已返回，但结果无法持久化；已保留全局锁：${_message(error)}';
        rethrow;
      }
      _attempt = updated;
      _verifyOutcome = WorkshopA7VerifyOutcome(
        verified: verified,
        message: message,
        resultPath: _join(writeDirectory, a7VerifyResultName),
        exitCode: result.exitCode,
        stdoutTail: _short(result.stdout),
      );
      return _verifyOutcome!;
    } catch (error) {
      _error = _message(error);
      if (spawnAttempted) {
        keepLock = true;
        blockedReason = blockedReason.isEmpty
            ? 'verify-app 进程可能已启动，但控制器异常：${_message(error)}'
            : blockedReason;
      }
      rethrow;
    } finally {
      _verifying = false;
      _verifyPreparing = false;
      _verifyCommitted = false;
      _preflightAborted = false;
      await _cleanupFlashStage(flashStage);
      await _finishLock(keepLock: keepLock, reason: blockedReason);
      _verifyReserved = false;
      _notifyListeners();
    }
  }

  bool _stillCurrent(int generation) => generation == _stateEpoch;

  Future<void> _acquireOperationLock({
    required String kind,
    required String versionPath,
    String? serial,
  }) async {
    if (_lock != null) {
      throw const WorkshopA7Exception('本控制器已持有全局 A7 硬件操作锁。');
    }
    _lock = await _A7OperationLock.acquire(
      path: operationLockPath,
      kind: kind,
      versionPath: versionPath,
      serial: serial,
      now: _now,
    );
  }

  Future<void> _finishLock({
    required bool keepLock,
    required String reason,
  }) async {
    final lock = _lock;
    _lock = null;
    if (lock == null) return;
    if (keepLock) {
      await lock.markBlocked(reason.isEmpty ? 'A7 操作结果未知，保留阻断。' : reason);
    } else {
      await lock.release();
    }
  }

  String get _lockPathForMessage {
    try {
      return operationLockPath;
    } catch (_) {
      return '<无法确定全局锁路径>';
    }
  }

  List<String> _writeArguments(
    WorkshopA7Plan plan,
    String serial,
    String? enrollment,
    String? enrollmentSha256, {
    required String artifactPath,
  }) =>
      <String>[
        _toolScript(),
        'flash',
        artifactPath,
        '--execute',
        if (usesUpdateProtocol) '--a7-protocol' else '--from-rom-dfu',
        '--serial',
        serial,
        '--sha256',
        plan.elfSha256,
        if (!usesUpdateProtocol) ...[
          '--a7-enrollment',
          enrollment!,
          '--a7-enrollment-sha256',
          enrollmentSha256!,
        ],
        '--output',
        receiptPath,
      ];

  Future<String> _probeUpdateProtocol(
    WorkshopA7Plan plan, {
    required String artifactPath,
  }) async {
    _throwIfPreflightAborted('写入');
    final result = await _runner.run(<String>[
      _toolScript(),
      'flash',
      artifactPath,
      '--a7-protocol-probe',
      '--sha256',
      plan.elfSha256,
    ], workingDirectory: _repositoryRoot, timeout: const Duration(seconds: 25));
    _throwIfPreflightAborted('写入');
    final parsed = _parseLastJson(result.stdout);
    final device = parsed?['device'];
    if (result.exitCode == 0 &&
        parsed?['ok'] == true &&
        parsed?['written'] == false &&
        parsed?['sha256'] == plan.elfSha256 &&
        device is Map &&
        device['protocol'] is int &&
        device['protocol'] == 1 &&
        device['serial'] is String &&
        _serialPattern.hasMatch(device['serial'] as String)) {
      return device['serial'] as String;
    }
    final error = parsed?['error']?.toString() ?? result.stderr;
    throw WorkshopA7Exception(
      '未能完成 A7 协议检查，未进入 DFU 或写入：'
      '${error.contains(' Windows：') ? error : _short(error)}',
    );
  }

  String _toolScript() =>
      _join(_repositoryRoot, _join('tools', 'crabit_sdk.py'));

  WorkshopA7ProcessRunner get _runner =>
      _processRunner ??
      WorkshopA7WindowsProcessRunner(
        pythonExecutable: _pythonExecutable,
        runtimeRoot: _repositoryRoot,
        isWindows: _isWindows,
      );

  void _requireWindows() {
    if (!_isWindows()) {
      throw const WorkshopA7Exception('A7 部署只支持 Windows 原生 Python。');
    }
    if (_sdkImageId.isEmpty ||
        !_isDigest(_sdkImageId.replaceFirst('sha256:', ''))) {
      throw const WorkshopA7Exception('工坊缺少固定的完整 SDK 镜像 ID。');
    }
    final root = Directory(_repositoryRoot);
    if (!root.existsSync() || !_isPlainFileSync(_toolScript())) {
      throw WorkshopA7Exception(
        '找不到工坊仓库或 tools/crabit_sdk.py：$_repositoryRoot',
      );
    }
  }

  String _versionPath() {
    final build = version.archivedBuild;
    if (build == null) return version.directory.absolute.path;
    if (!_buildIdPattern.hasMatch(build.id)) {
      throw const WorkshopA7Exception('Docker 构建版本 ID 无效。');
    }
    // Only the hardware journal is persistent on Windows. It is keyed by the
    // archive ID, never by a staging path that changes on reopen.
    final journals =
        _join(File(operationLockPath).parent.path, 'a7-operations');
    return _join(journals, build.id);
  }

  Future<void> _ensureArchiveJournal() async {
    await _checkArchiveJournal(create: true);
  }

  Future<void> _checkArchiveJournal({bool create = false}) async {
    if (version.archivedBuild == null) return;
    final root = File(operationLockPath).parent;
    final journals = Directory(_join(root.path, 'a7-operations'));
    String? canonicalParent;
    for (final path in [root.path, journals.path, _versionPath()]) {
      final dir = Directory(path);
      if (!await _pathPresent(path)) {
        if (!create) return;
        await dir.create();
      }
      if (!await _isPlainDirectory(path)) {
        throw const WorkshopA7Exception('A7 记录路径不是普通目录。');
      }
      final canonical = await dir.resolveSymbolicLinks();
      if (canonicalParent != null && !_isWithin(canonical, canonicalParent)) {
        throw const WorkshopA7Exception('A7 记录路径解析到工坊目录之外。');
      }
      canonicalParent = canonical;
    }
  }

  Future<Directory?> _stageArchiveFiles(WorkshopA7Plan plan) async {
    if (version.archivedBuild == null) return null;
    final bundle = await version.fetchFlashBundle();
    if (sha256.convert(bundle.artifact).toString() != plan.artifactSha256 ||
        sha256.convert(bundle.elf).toString() != plan.elfSha256) {
      throw const WorkshopA7Exception('Docker 产物与所选版本不一致。');
    }
    final stage = await Directory.systemTemp.createTemp('crabit-a7-');
    try {
      await File(_join(stage.path, a7ArtifactName))
          .writeAsBytes(bundle.artifact, flush: true);
      await File(_join(stage.path, a7ElfName))
          .writeAsBytes(bundle.elf, flush: true);
      return stage;
    } catch (_) {
      await _cleanupFlashStage(stage);
      rethrow;
    }
  }

  String _nativeArtifact(WorkshopA7Plan plan, Directory? stage) =>
      stage == null ? plan.artifactPath : _join(stage.path, a7ArtifactName);

  Future<void> _cleanupFlashStage(Directory? stage) async {
    if (stage == null) return;
    try {
      await stage.delete(recursive: true);
    } on FileSystemException {
      // Never let a cleanup failure discard hardware terminal evidence or
      // change the lock decision. The caller can remove the orphan later.
      _error ??= '未能清理烧录临时目录：${stage.path}';
    }
  }

  Future<WorkshopA7Plan> _inspectSnapshotAndExport() async {
    if (version.archivedBuild case final build?) {
      if (build.sdkImageId != _sdkImageId ||
          build.digest != version.digest ||
          !_isDigest(build.digest) ||
          !_buildIdPattern.hasMatch(build.buildId) ||
          !_appIdPattern.hasMatch(build.appId) ||
          !_isDigest(build.artifactSha256) ||
          !_isDigest(build.receiptSha256) ||
          !_isDigest(build.elfSha256)) {
        throw const WorkshopA7Exception('Docker 保存的构建记录与所选版本不一致。');
      }
      final record = 'docker:workshop/${build.id}';
      return WorkshopA7Plan(
        versionPath: _versionPath(),
        snapshotPath: '$record/snapshot',
        exportPath: '$record/export',
        buildReceiptPath: '$record/$a7BuildReceiptName',
        artifactPath: '$record/export/$a7ArtifactName',
        elfPath: '$record/export/$a7ElfName',
        snapshotDigest: build.digest,
        sdkImageId: build.sdkImageId,
        artifactSha256: build.artifactSha256,
        buildReceiptSha256: build.receiptSha256,
        elfSha256: build.elfSha256,
        appId: build.appId,
        buildId: build.buildId,
        payloadBytes: build.payloadBytes,
        capacityBytes: build.capacityBytes,
        spareRawBytes: build.spareRawBytes,
      );
    }
    final versionPath = await _canonicalDirectory(
      version.directory.path,
      '当前构建版本目录',
    );
    final snapshotPath = await _fixedDirectory(
      _join(versionPath, 'snapshot'),
      versionPath,
      '固定快照目录',
    );
    final exportPath = await _fixedDirectory(
      _join(versionPath, 'export'),
      versionPath,
      '固定 export 目录',
    );
    final snapshotManifestPath = await _fixedFile(
      _join(snapshotPath, a7SnapshotManifestName),
      versionPath,
    );
    final buildReceiptPath = await _fixedFile(
      _join(versionPath, a7BuildReceiptName),
      versionPath,
    );
    final artifactPath = await _fixedFile(
      _join(exportPath, a7ArtifactName),
      versionPath,
    );
    final elfPath = await _fixedFile(_join(exportPath, a7ElfName), versionPath);

    final snapshotEntries = (await Directory(
      snapshotPath,
    ).list().toList())
        .map((entity) => _basename(entity.path))
        .toSet();
    if (snapshotEntries.length != 2 ||
        !snapshotEntries.contains('app') ||
        !snapshotEntries.contains(a7SnapshotManifestName)) {
      throw const WorkshopA7Exception('固定快照目录只能包含 app/ 与 snapshot.json。');
    }
    final exportEntries = (await Directory(
      exportPath,
    ).list().toList())
        .map((entity) => _basename(entity.path))
        .toSet();
    if (exportEntries.length != 2 ||
        !exportEntries.contains(a7ArtifactName) ||
        !exportEntries.contains(a7ElfName)) {
      throw const WorkshopA7Exception(
        '固定 export 目录只能包含 artifact.json 与 crabit_st_a7_update.elf。',
      );
    }
    final appPath = await _fixedDirectory(
      _join(snapshotPath, 'app'),
      versionPath,
      '冻结 App 目录',
    );

    final snapshotManifest = _jsonObject(
      await _readText(snapshotManifestPath, 'snapshot.json'),
      'snapshot.json',
    );
    const snapshotKeys = <String>{
      'schema_version',
      'sdk_image_id',
      'app_sha256',
    };
    if (snapshotManifest.keys.toSet().length != snapshotKeys.length ||
        !snapshotManifest.keys.every(snapshotKeys.contains) ||
        snapshotManifest['schema_version'] != 1 ||
        snapshotManifest['app_sha256'] is! String ||
        snapshotManifest['sdk_image_id'] is! String) {
      throw const WorkshopA7Exception('snapshot.json 字段不完整。');
    }
    final snapshotDigest = snapshotManifest['app_sha256'] as String;
    if (!_isDigest(snapshotDigest) || snapshotDigest != version.digest) {
      throw const WorkshopA7Exception('冻结快照摘要与当前版本不一致。');
    }
    final sdkImageId = snapshotManifest['sdk_image_id'] as String;
    if (sdkImageId != _sdkImageId) {
      throw const WorkshopA7Exception('冻结快照的 SDK 镜像不是当前固定镜像。');
    }
    final recomputedSnapshot = await _snapshotAppDigest(appPath);
    if (recomputedSnapshot != snapshotDigest) {
      throw const WorkshopA7Exception('冻结快照内容已变化；拒绝使用旧确认。');
    }

    final buildReceiptText = await _readText(
      buildReceiptPath,
      a7BuildReceiptName,
    );
    final buildReceipt = _jsonObject(buildReceiptText, a7BuildReceiptName);
    final buildReceiptSha256 = await _fileDigest(buildReceiptPath);
    if (buildReceipt['ok'] != true ||
        buildReceipt['target'] != a7Target ||
        buildReceipt['layout'] != a7Layout ||
        buildReceipt['written'] != false ||
        buildReceipt['app_verified'] != false ||
        buildReceipt['app_sha256'] != snapshotDigest ||
        buildReceipt['sdk_image_id'] != sdkImageId ||
        buildReceipt['app_id'] is! String ||
        buildReceipt['build_id'] is! String ||
        buildReceipt['sha256'] is! String) {
      throw const WorkshopA7Exception('build-receipt.json 与固定快照不匹配。');
    }
    final expectedArtifactWsl =
        '${_cleanWslPath(version.wslDirectory)}/export/$a7ArtifactName';
    final expectedElfWsl =
        '${_cleanWslPath(version.wslDirectory)}/export/$a7ElfName';
    if (_cleanWslPath('${buildReceipt['artifact']}') != expectedArtifactWsl ||
        _cleanWslPath('${buildReceipt['elf']}') != expectedElfWsl) {
      throw const WorkshopA7Exception('build-receipt.json 的固定导出路径不匹配。');
    }

    final artifactText = await _readText(artifactPath, a7ArtifactName);
    final artifact = _jsonObject(artifactText, a7ArtifactName);
    const artifactKeys = <String>{
      'schema_version',
      'target',
      'app_id',
      'elf',
      'sha256',
      'build_id',
    };
    if (artifact.keys.toSet().length != artifactKeys.length ||
        !artifact.keys.every(artifactKeys.contains)) {
      throw const WorkshopA7Exception('artifact.json 含有未预期的字段。');
    }
    if (artifact['schema_version'] != 1 ||
        artifact['target'] != a7Target ||
        artifact['elf'] != a7ElfName ||
        artifact['app_id'] is! String ||
        !_appIdPattern.hasMatch(artifact['app_id'] as String) ||
        artifact['sha256'] is! String ||
        !_isDigest(artifact['sha256'] as String) ||
        artifact['build_id'] is! String ||
        !_buildIdPattern.hasMatch(artifact['build_id'] as String)) {
      throw const WorkshopA7Exception('artifact.json 元数据无效。');
    }
    if (artifact['app_id'] != buildReceipt['app_id'] ||
        artifact['build_id'] != buildReceipt['build_id'] ||
        artifact['sha256'] != buildReceipt['sha256']) {
      throw const WorkshopA7Exception(
        'artifact.json 与 build-receipt.json 不一致。',
      );
    }
    final elfSha256 = await _fileDigest(elfPath);
    if (elfSha256 != artifact['sha256']) {
      throw const WorkshopA7Exception('ELF 文件的 SHA-256 与 artifact.json 不一致。');
    }
    final artifactSha256 = await _fileDigest(artifactPath);
    final payload = buildReceipt['payload_bytes'];
    final capacity = buildReceipt['capacity_bytes'];
    final spare = buildReceipt['spare_raw_bytes'];
    if (payload is! int || capacity is! int || spare is! int) {
      throw const WorkshopA7Exception('build-receipt.json 缺少载荷尺寸。');
    }
    return WorkshopA7Plan(
      versionPath: versionPath,
      snapshotPath: snapshotPath,
      exportPath: exportPath,
      buildReceiptPath: buildReceiptPath,
      artifactPath: artifactPath,
      elfPath: elfPath,
      snapshotDigest: snapshotDigest,
      sdkImageId: sdkImageId,
      artifactSha256: artifactSha256,
      buildReceiptSha256: buildReceiptSha256,
      elfSha256: elfSha256,
      appId: artifact['app_id'] as String,
      buildId: artifact['build_id'] as String,
      payloadBytes: payload,
      capacityBytes: capacity,
      spareRawBytes: spare,
    );
  }

  Future<String> _runOfflineCheck(WorkshopA7Plan plan,
      {String? artifactPath}) async {
    final result = await _runner.run(
      <String>[
        _toolScript(),
        'flash',
        artifactPath ?? plan.artifactPath,
        '--sha256',
        plan.elfSha256,
      ],
      workingDirectory: _repositoryRoot,
      timeout: a7OfflineTimeout,
    );
    final parsed = _parseLastJson(result.stdout);
    final layout = parsed?['layout'];
    final ok = result.exitCode == 0 &&
        parsed != null &&
        parsed['ok'] == true &&
        parsed['written'] == false &&
        parsed['app_verified'] == false &&
        parsed['target'] == a7Target &&
        parsed['app_id'] == plan.appId &&
        parsed['build_id'] == plan.buildId &&
        parsed['sha256'] == plan.elfSha256 &&
        layout is Map &&
        layout['layout'] == a7Layout &&
        layout['a7_sdk_update'] == true;
    if (!ok) {
      final detail = _short(
        result.stderr.isNotEmpty ? result.stderr : result.stdout,
      );
      throw WorkshopA7Exception(
        detail.isEmpty ? '离线检查未通过。' : '离线检查未通过：$detail',
      );
    }
    return 'existing crabit_sdk.py flash 离线检查通过：$a7Layout，'
        '${plan.payloadBytes}/${plan.capacityBytes} bytes。'
        '此检查只校验固定产物，不探测设备。';
  }

  Future<({String digest, String path, String serial})> _recheckEnrollment(
    String path,
    String expectedSha256,
    String? expectedSerial,
  ) async {
    final input = path.trim();
    if (!await _isPlainFile(input)) {
      throw const WorkshopA7Exception('Enrollment 必须是普通非链接文件。');
    }
    final canonical = await File(input).resolveSymbolicLinks();
    if (!await _isPlainFile(canonical)) {
      throw const WorkshopA7Exception('Enrollment 规范化后不是普通非链接文件。');
    }
    final raw = await File(canonical).readAsBytes();
    final actual = sha256.convert(raw).toString();
    if (actual != expectedSha256) {
      throw const WorkshopA7Exception('Enrollment 文件的完整 SHA-256 与固定值不一致。');
    }
    final String decoded;
    try {
      decoded = utf8.decode(raw, allowMalformed: false);
    } on FormatException {
      throw const WorkshopA7Exception('Enrollment 不是有效的 UTF-8 JSON。');
    }
    final document = _strictJsonObject(decoded, 'Enrollment');
    const enrollmentKeys = <String>{
      'schema_version',
      'serial',
      'location',
      'resident_sha256',
      'identity_sha256',
      'programmer_sha256',
      'chip_id',
    };
    if (document.keys.toSet().length != enrollmentKeys.length ||
        !document.keys.every(enrollmentKeys.contains) ||
        document['schema_version'] is! int ||
        document['schema_version'] != 1 ||
        document['chip_id'] != '0x435' ||
        document['serial'] is! String ||
        !_serialPattern.hasMatch(document['serial'] as String) ||
        document['location'] is! String ||
        !RegExp(r'^[!-~]{1,256}$').hasMatch(document['location'] as String) ||
        document['resident_sha256'] is! String ||
        !_isDigest(document['resident_sha256'] as String) ||
        document['identity_sha256'] is! String ||
        !_isDigest(document['identity_sha256'] as String) ||
        document['programmer_sha256'] is! String ||
        !_isDigest(document['programmer_sha256'] as String)) {
      throw const WorkshopA7Exception('Enrollment 不是当前已签发的 A7 固定字段 JSON。');
    }
    final serial = document['serial'] as String;
    if (expectedSerial != null && serial != expectedSerial) {
      throw const WorkshopA7Exception('Enrollment 的序列号与指定序列号不一致。');
    }
    return (digest: actual, path: canonical, serial: serial);
  }

  Future<_WriteClassification> _classifyWrite(
    WorkshopA7ProcessResult result,
    WorkshopA7Plan plan,
    String serial,
  ) async {
    final parsed = _parseLastJson(result.stdout);
    final errorText = parsed?['error'] is String ? parsed!['error'] as String : '';
    final usbHelp = errorText.contains(' Windows：') ? errorText : '';
    final deployment = parsed?['deployment'];
    final deploymentStatus = deployment is Map && deployment['status'] is String
        ? deployment['status'] as String
        : null;
    final stdoutTail = _short(result.stdout);
    final strictStdout = result.exitCode == 0 &&
        parsed != null &&
        parsed['ok'] == true &&
        parsed['written'] == true &&
        parsed['app_verified'] == false &&
        parsed['target'] == a7Target &&
        parsed['app_id'] == plan.appId &&
        parsed['build_id'] == plan.buildId &&
        parsed['sha256'] == plan.elfSha256 &&
        deployment is Map &&
        deployment['status'] == 'application_cdc_returned' &&
        deployment['serial'] == serial &&
        (!usesUpdateProtocol ||
            (deployment['protocol'] is int && deployment['protocol'] == 1)) &&
        deployment['receipt'] is String &&
        _cleanWslPath(deployment['receipt'] as String) ==
            _cleanWslPath(receiptPath) &&
        deployment['writes_attempted'] is int &&
        (deployment['writes_attempted'] as int) > 0;
    final receipt = await _readWriteReceipt();
    final completeSuccess = strictStdout &&
        receipt.readable &&
        receipt.sawCdcReturned &&
        (!usesUpdateProtocol || receipt.cdcSerial == serial) &&
        (receipt.writesAttempted ?? 0) > 0;
    if (completeSuccess) {
      return _WriteClassification(
        status: WorkshopA7WriteStatus.succeeded,
        message: 'CLI 返回 written:true，且 JSONL 回执有 application_cdc_returned；'
            '写入/回读回执已保留。',
        deploymentStatus: deploymentStatus,
        stdoutTail: stdoutTail,
      );
    }
    if (result.exitCode == 0) {
      return _WriteClassification(
        status: WorkshopA7WriteStatus.outcomeUnknown,
        message: 'Python 已退出但缺少可核对的 written:true 或 JSONL 回执证据；结果未知。'
            '全局锁已保留为阻断：$_lockPathForMessage。'
            '不要自动删除；请人工监督确认手表状态后手动删除该锁文件。',
        deploymentStatus: deploymentStatus,
        stdoutTail: stdoutTail,
      );
    }
    if (receipt.reliableZeroWriteStop) {
      return _WriteClassification(
        status: WorkshopA7WriteStatus.failed,
        message:
            '${errorText.isNotEmpty ? '${usbHelp.isNotEmpty ? usbHelp : _short(errorText)}\n' : ''}'
            'CLI 在写入前可靠停止：JSONL 回执显示 writes_attempted=0，'
            '且没有擦除、下载或 GO 命令记录。没有发生 Flash 写入，'
            '但本版本仍保留终态尝试记录，不自动重试。',
        deploymentStatus: deploymentStatus,
        stdoutTail: stdoutTail,
      );
    }
    return _WriteClassification(
      status: WorkshopA7WriteStatus.outcomeUnknown,
      message: '${usbHelp.isEmpty ? '' : '$usbHelp\n'}'
          'Python 写入进程退出码 ${result.exitCode}，但 JSONL 回执'
          '${receipt.readable ? '显示已发出擦除/下载/GO 命令或未可靠停止' : '缺失或不可读'}；'
          '实际写入状态未知，不能视为安全失败，也不能自动重试。'
          '全局锁已保留为阻断：$_lockPathForMessage。'
          '不要自动删除；请人工监督确认手表状态后手动删除该锁文件。',
      deploymentStatus: deploymentStatus,
      stdoutTail: stdoutTail,
    );
  }

  Future<_WriteReceiptEvidence> _readWriteReceipt() async {
    const unreadable = _WriteReceiptEvidence(
      readable: false,
      stopped: false,
      writesAttempted: null,
      sawGatedCommand: true,
    );
    if (!await _isPlainFile(receiptPath)) return unreadable;
    final String text;
    try {
      text = await File(receiptPath).readAsString();
    } on FileSystemException {
      return unreadable;
    }
    var sawLine = false;
    var stopped = false;
    var sawGatedCommand = false;
    var sawCdcReturned = false;
    String? cdcSerial;
    int? writesAttempted;
    for (final line in text.split(RegExp(r'\r?\n'))) {
      final trimmed = line.trim();
      if (trimmed.isEmpty) continue;
      final Object? decoded;
      try {
        decoded = jsonDecode(trimmed);
      } on FormatException {
        return unreadable;
      }
      if (decoded is! Map) return unreadable;
      final stage = decoded['stage'];
      if (stage is! String || stage.isEmpty) return unreadable;
      sawLine = true;
      final writes = decoded['writes_attempted'];
      if (writes != null) {
        if (writes is! int || writes < 0) return unreadable;
        writesAttempted = writes;
      }
      if (stage == 'a7_deploy_stopped') stopped = true;
      if (stage == 'application_cdc_returned') {
        sawCdcReturned = true;
        final serial = decoded['serial'];
        cdcSerial = serial is String ? serial : null;
      }
      final args = decoded['args'];
      final protocolRead = usesUpdateProtocol &&
          args is List &&
          args.length == 4 &&
          args.every((arg) => arg is String) &&
          args.first == '-u' &&
          writes == 0;
      if ((stage == 'command_pending' && !protocolRead) ||
          stage == 'cube_recovery_readback_matched' ||
          stage == 'go_pending' ||
          stage == 'go_confirmed' ||
          stage == 'application_cdc_returned') {
        sawGatedCommand = true;
      }
    }
    if (!sawLine) return unreadable;
    return _WriteReceiptEvidence(
      readable: true,
      stopped: stopped,
      writesAttempted: writesAttempted,
      sawGatedCommand: sawGatedCommand,
      sawCdcReturned: sawCdcReturned,
      cdcSerial: cdcSerial,
    );
  }

  Future<void> _createAttempt(WorkshopA7Attempt attempt) async {
    if (!_isWithin(attempt.writeDirectory, _versionPath()) ||
        !_isWithin(attempt.recordPath, attempt.writeDirectory) ||
        !_isWithin(attempt.receiptPath, attempt.writeDirectory)) {
      throw const WorkshopA7Exception('写入记录路径不在固定版本目录内。');
    }
    // Check the fixed CLI receipt before creating the directory/marker, so a
    // collision is a clean pre-spawn failure rather than a poisoned record.
    if (await _pathPresent(attempt.receiptPath)) {
      throw const WorkshopA7Exception('固定 CLI 回执路径已存在；拒绝覆盖。');
    }
    final directory = Directory(attempt.writeDirectory);
    final type = await FileSystemEntity.type(
      directory.path,
      followLinks: false,
    );
    if (type != FileSystemEntityType.notFound) {
      throw const WorkshopA7Exception('该版本已有写入尝试记录或冲突路径；拒绝覆盖。');
    }
    try {
      await directory.create(recursive: false);
    } on FileSystemException {
      throw const WorkshopA7Exception('该版本已有写入尝试记录；拒绝重叠写入。');
    }
    final record = File(attempt.recordPath);
    await record.create(exclusive: true);
    await record.writeAsString(
      '${jsonEncode(attempt.toJson())}\n',
      flush: true,
    );
  }

  Future<void> _saveAttempt(WorkshopA7Attempt attempt) async {
    if (!_isWithin(attempt.recordPath, attempt.writeDirectory)) {
      throw const WorkshopA7Exception('尝试记录路径不在固定写入目录内。');
    }
    if (await FileSystemEntity.type(attempt.recordPath, followLinks: false) ==
        FileSystemEntityType.link) {
      throw const WorkshopA7Exception('尝试记录是链接；拒绝写入。');
    }
    final file = File(attempt.recordPath);
    await file.writeAsString('${jsonEncode(attempt.toJson())}\n', flush: true);
  }

  Future<bool> _createVerifyAttempt(WorkshopA7Attempt attempt) async {
    if (!await _isPlainDirectory(attempt.writeDirectory)) {
      throw const WorkshopA7Exception('固定写入目录不是普通目录；拒绝 verify。');
    }
    final markerPath = _join(attempt.writeDirectory, a7VerifyAttemptName);
    if (!_isWithin(markerPath, attempt.writeDirectory)) {
      throw const WorkshopA7Exception('verify 标记路径不在固定写入目录内。');
    }
    final marker = File(markerPath);
    try {
      await marker.create(exclusive: true);
      await marker.writeAsString(
        '${jsonEncode(<String, Object?>{
              'schema_version': 1,
              'plan_digest': attempt.planDigest,
              'attempt_record': attempt.recordPath,
              'version_path': attempt.versionPath,
              'serial': attempt.serial,
              'created_at': _now().toUtc().toIso8601String()
            })}\n',
        flush: true,
      );
      return true;
    } on FileSystemException {
      return false;
    }
  }

  Future<void> _saveVerifyResult(
    WorkshopA7Plan plan,
    String port,
    String serial,
    WorkshopA7ProcessResult result,
    bool verified,
    String message,
  ) async {
    final path = _join(writeDirectory, a7VerifyResultName);
    if (!_isWithin(path, writeDirectory)) {
      throw const WorkshopA7Exception('verify 结果路径不在固定写入目录内。');
    }
    final type = await FileSystemEntity.type(path, followLinks: false);
    if (type == FileSystemEntityType.link ||
        type == FileSystemEntityType.directory) {
      throw const WorkshopA7Exception('verify 结果路径是链接或目录；拒绝写入。');
    }
    final file = File(path);
    await file.writeAsString(
      '${jsonEncode(<String, Object?>{
            'schema_version': 1,
            'plan_digest': plan.digest,
            'port': port,
            'serial': serial,
            'exit_code': result.exitCode,
            'app_verified': verified,
            'message': message,
            'stdout_tail': _short(result.stdout),
            'stderr_tail': _short(result.stderr)
          })}\n',
      flush: true,
    );
  }

  Future<WorkshopA7Attempt?> _readAttemptIfPresent() async {
    await _checkArchiveJournal();
    final type = await FileSystemEntity.type(
      writeDirectory,
      followLinks: false,
    );
    if (type == FileSystemEntityType.notFound) return null;
    if (type != FileSystemEntityType.directory) {
      return WorkshopA7Attempt(
        recordPath: attemptPath,
        writeDirectory: writeDirectory,
        receiptPath: receiptPath,
        status: 'malformed',
        verifyAttempted: true,
        malformed: true,
        message: '固定写入路径不是普通目录；按未知/阻断处理。',
      );
    }
    Map<String, dynamic>? document;
    final record = File(attemptPath);
    if (await _isPlainFile(record.path)) {
      try {
        document = _jsonObject(await record.readAsString(), a7AttemptName);
      } catch (_) {
        document = null;
      }
    }
    final markerType = await FileSystemEntity.type(
      _join(writeDirectory, a7VerifyAttemptName),
      followLinks: false,
    );
    return WorkshopA7Attempt.load(
      document: document,
      recordPath: attemptPath,
      writeDirectory: writeDirectory,
      receiptPath: receiptPath,
      verifyAttempted: markerType != FileSystemEntityType.notFound,
    );
  }

  Future<String> _canonicalDirectory(String path, String label) async {
    final type = await FileSystemEntity.type(path, followLinks: false);
    if (type != FileSystemEntityType.directory) {
      throw WorkshopA7Exception('$label 缺失或不是普通目录。');
    }
    return Directory(path).resolveSymbolicLinks();
  }

  Future<String> _fixedDirectory(String path, String root, String label) async {
    final canonical = await _canonicalDirectory(path, label);
    if (!_isWithin(canonical, root)) {
      throw WorkshopA7Exception('$label 解析到版本目录之外。');
    }
    return canonical;
  }

  Future<String> _fixedFile(String path, String root) async {
    if (!await _isPlainFile(path)) {
      throw WorkshopA7Exception('固定文件缺失或不是普通非链接文件：$path');
    }
    final canonical = await File(path).resolveSymbolicLinks();
    if (!_isWithin(canonical, root)) {
      throw WorkshopA7Exception('固定文件解析到版本目录之外：$path');
    }
    return canonical;
  }

  Future<String> _readText(String path, String label) async {
    try {
      return await File(path).readAsString();
    } on FileSystemException catch (error) {
      throw WorkshopA7Exception('无法读取 $label：${error.message}');
    }
  }

  Future<String> _fileDigest(String path) async {
    final digest = await sha256.bind(File(path).openRead()).first;
    return digest.toString();
  }

  Future<String> _snapshotAppDigest(String appPath) async {
    final sink = _DigestSink();
    final input = sha256.startChunkedConversion(sink);

    Future<void> visit(String path, String relative) async {
      final type = await FileSystemEntity.type(path, followLinks: false);
      if (type == FileSystemEntityType.link) {
        throw const WorkshopA7Exception('冻结快照不能包含链接或重解析点。');
      }
      if (type == FileSystemEntityType.directory) {
        input.add(utf8.encode('${jsonEncode(<String>['dir', relative])}\n'));
        final children = await (Directory(
          path,
        ).list(followLinks: false).toList());
        children.sort((a, b) => _basename(a.path).compareTo(_basename(b.path)));
        for (final child in children) {
          final name = _basename(child.path);
          await visit(child.path, relative == '.' ? name : '$relative/$name');
        }
        return;
      }
      if (type == FileSystemEntityType.file && relative != '.') {
        final digest = await _fileDigest(path);
        input.add(
          utf8.encode('${jsonEncode(<String>['file', relative, digest])}\n'),
        );
        return;
      }
      throw WorkshopA7Exception('冻结快照包含不支持的条目：$path');
    }

    await visit(appPath, '.');
    input.close();
    final value = sink.value;
    if (value == null) {
      throw const WorkshopA7Exception('无法计算冻结快照摘要。');
    }
    return value.toString();
  }

  Map<String, dynamic>? _parseLastJson(String text) {
    for (final line in text.trim().split(RegExp(r'\r?\n')).reversed) {
      final candidate = line.trim();
      if (candidate.isEmpty) continue;
      try {
        final value = jsonDecode(candidate);
        if (value is Map<String, dynamic>) return value;
        if (value is Map) return value.cast<String, dynamic>();
      } on FormatException {
        continue;
      }
    }
    return null;
  }

  WorkshopA7Attempt _withAttempt(
    WorkshopA7Attempt attempt, {
    String? status,
    int? exitCode,
    bool? writeSucceeded,
    String? message,
    bool? verifyAttempted,
    bool? verifySucceeded,
  }) =>
      WorkshopA7Attempt(
        recordPath: attempt.recordPath,
        writeDirectory: attempt.writeDirectory,
        receiptPath: attempt.receiptPath,
        status: status ?? attempt.status,
        planDigest: attempt.planDigest,
        versionPath: attempt.versionPath,
        snapshotDigest: attempt.snapshotDigest,
        sdkImageId: attempt.sdkImageId,
        artifactSha256: attempt.artifactSha256,
        elfSha256: attempt.elfSha256,
        appId: attempt.appId,
        buildId: attempt.buildId,
        serial: attempt.serial,
        enrollmentSha256: attempt.enrollmentSha256,
        updateProtocol: attempt.updateProtocol,
        createdAt: attempt.createdAt,
        exitCode: exitCode ?? attempt.exitCode,
        writeSucceeded: writeSucceeded ?? attempt.writeSucceeded,
        message: message ?? attempt.message,
        verifyAttempted: verifyAttempted ?? attempt.verifyAttempted,
        verifySucceeded: verifySucceeded ?? attempt.verifySucceeded,
        malformed: attempt.malformed,
      );
}

String _basename(String path) {
  final parts = path.split(RegExp(r'[\\/]'));
  return parts.isEmpty ? path : parts.last;
}

String _short(String value) {
  final trimmed = value.trim();
  return trimmed.length <= 1200
      ? trimmed
      : trimmed.substring(trimmed.length - 1200);
}
