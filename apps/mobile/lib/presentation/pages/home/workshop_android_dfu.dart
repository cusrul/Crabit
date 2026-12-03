import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

const workshopUsbChannel = MethodChannel('crabit/workshop_usb');
const workshopBw16LoaderSha256 =
    '9307121385cb390dfd2da64da2c6c515f17b5a9556b3d04021487c9b9f220b55';
const workshopBw16LoaderLength = 4688;
const workshopBw16LoaderAddress = 0x082000;
final _serialPattern = RegExp(r'^[0-9A-Fa-f]{12}$');
final _buildPattern = RegExp(r'^[0-9a-fA-F]{32}$');
final _sha256Pattern = RegExp(r'^[0-9a-f]{64}$');
const _uncertainRecovery =
    '结果不确定，已停止自动重试；安全恢复需要重启 App，并可能需要在手表上手动处理'
    '（断开 USB、按键或断电），请手动确认手表状态。';

@immutable
class WorkshopDfuPin {
  const WorkshopDfuPin({
    required this.serial,
    required this.layout,
    required this.build,
  });

  final String serial;
  final int layout;
  final String build;

  factory WorkshopDfuPin.fromReply(Map<String, Object?> reply) {
    final serial = reply['serial'];
    final scheme = reply['scheme'];
    final layout = reply['layout'];
    final build = reply['build_id'];
    if (serial is! String ||
        !_serialPattern.hasMatch(serial) ||
        scheme != 'a7' ||
        layout is! int ||
        layout != 3 ||
        build is! String ||
        !_buildPattern.hasMatch(build)) {
      throw const FormatException('未确认 A7 布局 3 和固件版本。');
    }
    return WorkshopDfuPin(
      serial: serial.toUpperCase(),
      layout: layout,
      build: build.toLowerCase(),
    );
  }

  Map<String, Object?> get arguments => {
        'serial': serial,
        'layout': layout,
        'build_id': build,
      };
}

@immutable
class WorkshopBw16Loader {
  const WorkshopBw16Loader({
    required this.fileName,
    required this.sha256,
    required this.length,
    required this.address,
  });

  final String fileName;
  final String sha256;
  final int length;
  final int address;

  factory WorkshopBw16Loader.fromReply(Map<String, Object?> reply) {
    final name = reply['file_name'];
    final sha = reply['sha256'];
    final length = reply['length'];
    final address = reply['address'];
    if (name is! String ||
        name.isEmpty ||
        sha is! String ||
        !_sha256Pattern.hasMatch(sha) ||
        sha != workshopBw16LoaderSha256 ||
        length is! int ||
        length != workshopBw16LoaderLength ||
        address is! int ||
        address != workshopBw16LoaderAddress) {
      throw const FormatException('本地加载器不是批准的 4688 字节 RAM 镜像。');
    }
    return WorkshopBw16Loader(
      fileName: name,
      sha256: sha,
      length: length,
      address: address,
    );
  }
}

abstract interface class WorkshopDfuGateway {
  Future<Map<String, Object?>> probe();

  Future<Map<String, Object?>> enter(WorkshopDfuPin pin);

  Future<Map<String, Object?>> returnNormal();

  Future<Map<String, Object?>> pickBw16Loader();

  Future<Map<String, Object?>> bw16RamPreflight(WorkshopDfuPin pin);
}

class PlatformWorkshopDfuGateway implements WorkshopDfuGateway {
  const PlatformWorkshopDfuGateway();

  static const _referenceBuild = String.fromEnvironment('CRABIT_A7_READ_BUILD');
  static const _firstPage = String.fromEnvironment('CRABIT_A7_READ_PAGE_1');
  static const _secondPage = String.fromEnvironment('CRABIT_A7_READ_PAGE_2');

  bool qualifiesRead(WorkshopDfuPin pin) =>
      kDebugMode &&
      pin.build == _referenceBuild &&
      _sha256Pattern.hasMatch(_firstPage) &&
      _sha256Pattern.hasMatch(_secondPage) &&
      _firstPage != _secondPage;

  @override
  Future<Map<String, Object?>> probe() async =>
      await workshopUsbChannel.invokeMapMethod<String, Object?>('probe') ??
      const {};

  @override
  Future<Map<String, Object?>> enter(WorkshopDfuPin pin) async {
    final qualify = qualifiesRead(pin);
    final reply = await workshopUsbChannel.invokeMapMethod<String, Object?>(
      qualify ? 'qualifyA7Read' : 'enterDfu',
      {
        ...pin.arguments,
        if (qualify) 'first_page_sha256': _firstPage,
        if (qualify) 'second_page_sha256': _secondPage,
      },
    ) ??
        const {};
    if (qualify &&
        (reply['a7_read_verified'] != true ||
            reply['first_page_sha256'] != _firstPage ||
            reply['second_page_sha256'] != _secondPage)) {
      throw PlatformException(
        code: 'a7_read_unconfirmed',
        message: '未确认两个 App 页的回读摘要。',
        details: const {'return_blocked': true},
      );
    }
    return reply;
  }

  @override
  Future<Map<String, Object?>> returnNormal() async =>
      await workshopUsbChannel.invokeMapMethod<String, Object?>(
        'returnNormal',
      ) ??
      const {};

  @override
  Future<Map<String, Object?>> pickBw16Loader() async =>
      await workshopUsbChannel.invokeMapMethod<String, Object?>(
        'pickBw16Loader',
      ) ??
      const {};

  @override
  Future<Map<String, Object?>> bw16RamPreflight(WorkshopDfuPin pin) async =>
      await workshopUsbChannel.invokeMapMethod<String, Object?>(
        'bw16RamPreflight',
        pin.arguments,
      ) ??
      const {};
}

enum WorkshopDfuPhase { idle, checked, entered, returned, uncertain }

class WorkshopDfuController extends ChangeNotifier {
  WorkshopDfuController({WorkshopDfuGateway? gateway})
      : _gateway = gateway ?? const PlatformWorkshopDfuGateway();

  final WorkshopDfuGateway _gateway;

  WorkshopDfuPhase _phase = WorkshopDfuPhase.idle;
  WorkshopDfuPin? _pin;
  bool _busy = false;
  bool _recoveryReturn = false;
  WorkshopBw16Loader? _loader;
  String? _ramOutcome;
  String? _bridgeExitOutcome;
  bool _bridgeUncertain = false;
  String? _status;
  String? _errorCode;

  WorkshopDfuPhase get phase => _phase;
  WorkshopDfuPin? get pin => _pin;
  bool get busy => _busy;
  String? get status => _status;
  String? get errorCode => _errorCode;
  WorkshopBw16Loader? get loader => _loader;
  String? get ramOutcome => _ramOutcome;
  String? get bridgeExitOutcome => _bridgeExitOutcome;

  // A read-only probe is always safe: while the watch is still in DFU the
  // native side rejects it with `dfu_preexisting`, which preserves the
  // session; if the watch already booted normally, the same probe confirms it.
  bool get canProbe => !_busy && !_bridgeUncertain;
  bool get canEnter =>
      !_busy && !_bridgeUncertain && _phase == WorkshopDfuPhase.checked;
  bool get willQualifyRead {
    final gateway = _gateway;
    final pin = _pin;
    return gateway is PlatformWorkshopDfuGateway &&
        pin != null &&
        gateway.qualifiesRead(pin);
  }
  bool get canReturn =>
      !_busy && (_phase == WorkshopDfuPhase.entered || _recoveryReturn);
  bool get canPickLoader =>
      !_busy &&
      _phase != WorkshopDfuPhase.entered &&
      _phase != WorkshopDfuPhase.uncertain;
  bool get canRamPreflight =>
      !_busy &&
      !_bridgeUncertain &&
      _loader != null &&
      (_phase == WorkshopDfuPhase.checked ||
          _phase == WorkshopDfuPhase.returned);

  Future<void> probe() async {
    if (!canProbe) return;
    _busy = true;
    _errorCode = null;
    _status = '正在以只读方式检查手表…';
    notifyListeners();
    try {
      final reply = await _gateway.probe();
      final pin = WorkshopDfuPin.fromReply(reply);
      // Entered or uncertain: a successful read-only reply may only close
      // the session when it matches the identity pinned before entry.
      if (_phase == WorkshopDfuPhase.uncertain ||
          _phase == WorkshopDfuPhase.entered) {
        final prior = _pin;
        if (prior == null ||
            pin.serial != prior.serial ||
            pin.layout != prior.layout ||
            pin.build != prior.build) {
          throw const FormatException('返回后的序列号、布局或构建号与会话不一致。');
        }
        _pin = pin;
        _phase = WorkshopDfuPhase.returned;
        _recoveryReturn = false;
        _status = '已通过只读检查确认返回正常模式：${pin.serial} · '
            'A7 布局 ${pin.layout}\n构建号未变：${pin.build}';
      } else {
        _pin = pin;
        _phase = WorkshopDfuPhase.checked;
        _recoveryReturn = false;
        _status = '已固定手表 ${pin.serial} · A7 布局 ${pin.layout}\n'
            '当前版本：${pin.build}';
      }
    } on PlatformException catch (error) {
      // A rejected read must not erase a checked or uncertain session.
      _errorCode = error.code;
      _status = '检查失败：${error.message ?? '请检查 OTG 连接和 USB 授权。'}';
    } on FormatException catch (error) {
      _errorCode = 'bad_reply';
      _status = '检查失败：${error.message}';
    } catch (_) {
      _errorCode = 'probe_failed';
      _status = '检查失败：当前无法读取手表，请检查 App 版本和 OTG 连接。';
    } finally {
      _busy = false;
      notifyListeners();
    }
  }

  Future<void> pickLoader() async {
    if (!canPickLoader) return;
    _busy = true;
    _errorCode = null;
    _status = '正在通过系统文件选择器读取本地 BW16 加载器…';
    notifyListeners();
    try {
      final reply = await _gateway.pickBw16Loader();
      final loader = WorkshopBw16Loader.fromReply(reply);
      _loader = loader;
      _status = '已固定本地加载器：${loader.fileName}\n'
          'SHA-256 ${loader.sha256}\n'
          'RAM 地址 0x${loader.address.toRadixString(16).padLeft(8, '0')}'
          ' · ${loader.length} 字节；尚未打开 USB。';
    } on PlatformException catch (error) {
      _errorCode = error.code;
      _status = '加载器选择失败：${error.message ?? '请重新选择本地文件。'}';
    } on FormatException catch (error) {
      _errorCode = 'loader_hash_mismatch';
      _loader = null;
      _status = '加载器选择失败：${error.message}';
    } catch (_) {
      _errorCode = 'loader_picker_failed';
      _status = '加载器选择失败：当前无法读取本地文件。';
    } finally {
      _busy = false;
      notifyListeners();
    }
  }

  Future<void> ramPreflight() async {
    if (!canRamPreflight) return;
    final pin = _pin;
    final loader = _loader;
    if (pin == null || loader == null) return;
    _busy = true;
    _errorCode = null;
    _ramOutcome = 'not_started';
    _bridgeExitOutcome = 'not_attempted';
    _status = '正在执行 BW16 RAM 预检：只写入加载器并启动，不擦写 Flash…';
    notifyListeners();
    try {
      final reply = await _gateway.bw16RamPreflight(pin);
      final serial = reply['serial'];
      final scheme = reply['scheme'];
      final layout = reply['layout'];
      final build = reply['build_id'];
      if (serial != pin.serial ||
          scheme != 'a7' ||
          layout != pin.layout ||
          build != pin.build) {
        throw const FormatException('预检返回的手表身份与已固定会话不一致。');
      }
      if (reply['loader_sha256'] != loader.sha256 ||
          reply['loader_length'] != loader.length ||
          reply['loader_address'] != loader.address) {
        throw const FormatException('预检使用的加载器与已选文件不一致。');
      }
      final ram = reply['ram_outcome'];
      final exit = reply['bridge_exit_outcome'];
      if (reply['phase'] != 'preflight_passed' || ram != 'pass' || exit != 'exited') {
        throw const FormatException('RAM 同步或桥退出阶段未被确认。');
      }
      _ramOutcome = 'pass';
      _bridgeExitOutcome = 'exited';
      _bridgeUncertain = false;
      _status = 'RAM 预检通过：加载器已在 0x'
          '${loader.address.toRadixString(16).padLeft(8, '0')} 后启动并同步。\n'
          '桥已确认退出；未发送擦除、Flash 写入、SPI 初始化或复位命令。\n'
          '这不证明 BW16 正常启动，也不代表可以开始写入。';
    } on PlatformException catch (error) {
      final details = error.details;
      if (details is Map) {
        final ram = details['ram_outcome'];
        final exit = details['bridge_exit_outcome'];
        if (ram is String) _ramOutcome = ram;
        if (exit is String) _bridgeExitOutcome = exit;
        if (details['retry_safe'] == false) _bridgeUncertain = true;
      }
      if (_bridgeExitOutcome == 'failed' ||
          _bridgeExitOutcome == 'not_confirmed') {
        _bridgeUncertain = true;
      }
      _errorCode = error.code;
      _status = 'RAM 预检未完成：${error.message ?? '请先手动确认手表状态。'}\n'
          'RAM：${_ramLabel(_ramOutcome)}；桥：${_exitLabel(_bridgeExitOutcome)}'
          '${_bridgeUncertain ? '\n$_uncertainRecovery' : ''}';
    } on FormatException catch (error) {
      _errorCode = 'bad_reply';
      _bridgeUncertain = true;
      _status = 'RAM 预检结果未确认：${error.message}\n$_uncertainRecovery';
    } catch (_) {
      _errorCode = 'preflight_failed';
      _bridgeUncertain = true;
      _status = 'RAM 预检中断：$_uncertainRecovery';
    } finally {
      _busy = false;
      notifyListeners();
    }
  }

  String _ramLabel(String? value) => switch (value) {
        'pass' => '通过',
        'failed' => '失败',
        'not_started' => '未开始',
        _ => '未确认',
      };

  String _exitLabel(String? value) => switch (value) {
        'exited' => '已确认退出',
        'failed' => '退出失败',
        'not_attempted' => '未发送退出',
        'not_confirmed' => '状态不确定，未退出',
        _ => '未确认',
      };

  Future<void> enter() async {
    if (!canEnter) return;
    final pin = _pin;
    if (pin == null) return;
    _busy = true;
    _errorCode = null;
    _status = '正在请求手表进入 ROM DFU…';
    notifyListeners();
    try {
      final reply = await _gateway.enter(pin);
      final phase = reply['phase'];
      if (phase != 'entered' && phase != 'entered_unverified') {
        throw const FormatException('ROM DFU 会话阶段未被确认。');
      }
      _phase = WorkshopDfuPhase.entered;
      final serial = reply['serial'];
      if (serial is! String || serial.toUpperCase() != pin.serial) {
        throw const FormatException('ROM DFU 会话序列号与已固定身份不一致。');
      }
      if (reply['dfu_permission'] == true) {
        final readiness = reply['rom_status_cleared'] == true
            ? '已清除一次已识别的 ROM 状态并确认 dfuIDLE。'
            : '已确认 dfuIDLE。';
        final read = reply['a7_read_verified'] == true
            ? '\n已核对两个不同地址的 App 页回读摘要，未擦写 Flash。'
            : '';
        _status = '已进入 ROM DFU：${pin.serial}\n$readiness$read\n'
            '请在手表的 DFU 会话结束后按“返回正常模式”；不会自动返回。';
      } else {
        _status = '手表已进入 ROM DFU，但 DFU 访问尚未授权。\n'
            '请按“返回正常模式”并在系统提示中允许 USB 访问。';
      }
    } on PlatformException catch (error) {
      _errorCode = error.code;
      final details = error.details;
      if (details is Map && details['return_blocked'] == true) {
        _phase = WorkshopDfuPhase.uncertain;
        _recoveryReturn = false;
      } else if (details is Map && details['entry_attempted'] == true) {
        _phase = WorkshopDfuPhase.entered;
        _recoveryReturn = true;
      }
      final hint = _phase == WorkshopDfuPhase.uncertain
          ? '\n请手动复位手表，再用只读检查确认；不会再次发送。'
          : '';
      _status = '进入失败：${error.message ?? '请勿盲目重试，先确认手表状态。'}$hint';
    } on FormatException catch (error) {
      _errorCode = 'bad_reply';
      _phase = WorkshopDfuPhase.entered;
      _recoveryReturn = true;
      _status = '进入状态未确认：${error.message}\n'
          '请先尝试“返回正常模式”，不要自动重试进入。';
    } catch (_) {
      _errorCode = 'enter_failed';
      _status = '进入失败：USB 操作中断，请先确认手表状态。';
    } finally {
      _busy = false;
      notifyListeners();
    }
  }

  Future<void> returnNormal() async {
    if (!canReturn) return;
    final pin = _pin;
    if (pin == null) return;
    _busy = true;
    _errorCode = null;
    _status = '正在请求手表返回正常模式…';
    notifyListeners();
    try {
      final reply = await _gateway.returnNormal();
      final returned = WorkshopDfuPin.fromReply(reply);
      if (returned.serial != pin.serial) {
        throw const FormatException('返回后的 USB 序列号与会话不一致。');
      }
      if (returned.layout != pin.layout) {
        throw const FormatException('返回后的 A7 布局与会话不一致。');
      }
      if (returned.build != pin.build) {
        throw const FormatException('返回后的构建号与会话不一致。');
      }
      _pin = returned;
      _phase = WorkshopDfuPhase.returned;
      _recoveryReturn = false;
      _status = '已返回正常模式：${returned.serial} · A7 布局 ${returned.layout}\n'
          '构建号未变：${returned.build}';
    } on PlatformException catch (error) {
      _errorCode = error.code;
      final details = error.details;
      final leaveIssued = details is Map && details['leave_issued'] == true;
      if (leaveIssued) {
        _phase = WorkshopDfuPhase.uncertain;
        _recoveryReturn = false;
        _status = '返回结果不确定：已发送过正常启动交接，已停止再次发送。\n'
            '请用“检查手表（只读）”确认状态，不要盲目重试。';
      } else {
        _status = '返回未完成：${error.message ?? '正常启动交接未发送，可重新核对后显式再试。'}';
      }
    } on FormatException catch (error) {
      // A parsed reply means the leave path ran; a mismatch is uncertain.
      _errorCode = 'bad_reply';
      _phase = WorkshopDfuPhase.uncertain;
      _recoveryReturn = false;
      _status = '返回状态未确认：${error.message}\n已停止再次发送，请用只读检查确认。';
    } catch (_) {
      _errorCode = 'return_failed';
      _phase = WorkshopDfuPhase.uncertain;
      _recoveryReturn = false;
      _status = '返回结果不确定：USB 操作中断，已停止再次发送，请用只读检查确认。';
    } finally {
      _busy = false;
      notifyListeners();
    }
  }
}
