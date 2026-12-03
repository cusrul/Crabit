import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'workshop_android_dfu.dart';

/// Debug-only A7 flash diagnostics. Baseline and compare are read-only; the
/// page erase is a separate, explicitly confirmed one-shot on a watch that the
/// native side has enrolled as a disposable test device.
class WorkshopAndroidDfuLab extends StatefulWidget {
  const WorkshopAndroidDfuLab({super.key, this.onBusyChanged});

  /// Lets a host dialog block dismissal while a native operation is pending.
  final ValueChanged<bool>? onBusyChanged;

  @override
  State<WorkshopAndroidDfuLab> createState() => _WorkshopAndroidDfuLabState();
}

class _WorkshopAndroidDfuLabState extends State<WorkshopAndroidDfuLab> {
  static final _serialPattern = RegExp(r'^[0-9A-Fa-f]{12}$');
  static final _sha256Pattern = RegExp(r'^[0-9a-fA-F]{64}$');

  /// The current daily watch must never be used as an erase target, even when
  /// the native enrollment check is bypassed by a wrong configuration.
  static const _currentWatchSerial = '208F398D4834';

  final _readSerial = TextEditingController();
  final _eraseSerial = TextEditingController();
  final _eraseSha = TextEditingController();
  final _erasePage = TextEditingController();

  String? _profile;
  bool _busy = false;
  bool _eraseStopped = false;
  bool _statusIsError = false;
  String _status = '等待显式操作；不会自动发送任何命令。';
  String? _baselineText;
  String? _compareText;
  String? _reportText;

  @override
  void dispose() {
    _readSerial.dispose();
    _eraseSerial.dispose();
    _eraseSha.dispose();
    _erasePage.dispose();
    super.dispose();
  }

  String? _serialOf(TextEditingController controller) {
    final text = controller.text.trim();
    return _serialPattern.hasMatch(text) ? text.toUpperCase() : null;
  }

  int? _pageOf(String text) {
    final page = int.tryParse(text.trim());
    if (page == null || page < 10 || page > 116) return null;
    return page;
  }

  void _start(String message) {
    widget.onBusyChanged?.call(true);
    setState(() {
      _busy = true;
      _statusIsError = false;
      _status = message;
    });
  }

  void _finish() {
    if (!mounted) return;
    setState(() => _busy = false);
    widget.onBusyChanged?.call(false);
  }

  void _fail(String message) {
    if (!mounted) return;
    setState(() {
      _statusIsError = true;
      _status = message;
    });
  }

  List<int> _changedPages(Object? raw, {required bool optional}) {
    if (raw == null) {
      if (optional) return const <int>[];
      throw const FormatException('原生端未返回变更页列表。');
    }
    if (raw is! List) {
      throw const FormatException('原生端返回的变更页列表格式无效。');
    }
    final pages = <int>[];
    for (final item in raw) {
      if (item is! int || item < 0 || item > 127) {
        throw const FormatException('原生端返回的变更页号无效。');
      }
      pages.add(item);
    }
    return pages;
  }

  String _pagesLabel(List<int> pages) =>
      pages.isEmpty ? '无变更页' : '变更页：${pages.join(', ')}';

  String _flashOf(Map<String, Object?> reply) {
    final flash = reply['flash_sha256'];
    if (flash is! String || !_sha256Pattern.hasMatch(flash)) {
      throw const FormatException('原生端未返回有效的 Flash SHA-256。');
    }
    return flash.toLowerCase();
  }

  String _serialOfReply(Map<String, Object?> reply, String expected) {
    final serial = reply['serial'];
    if (serial is! String || serial.toUpperCase() != expected) {
      throw const FormatException('原生端返回的序列号与请求不一致。');
    }
    return serial.toUpperCase();
  }

  Future<void> _baseline() async {
    if (_busy) return;
    final serial = _serialOf(_readSerial);
    if (serial == null) {
      _fail('请输入 12 位十六进制序列号后再读取基线。');
      return;
    }
    setState(() {
      _baselineText = null;
      _compareText = null;
    });
    _start('正在以只读方式读取 A7 基线；不复位、不清除…');
    try {
      final reply = await workshopUsbChannel.invokeMapMethod<String, Object?>(
            'a7LabBaseline',
            {'serial': serial},
          ) ??
          const <String, Object?>{};
      final returned = _serialOfReply(reply, serial);
      final flash = _flashOf(reply);
      final pages = _changedPages(reply['changed_pages'], optional: true);
      if (!mounted) return;
      setState(() {
        _baselineText = '序列号：$returned\n'
            'Flash SHA-256：$flash\n'
            '${_pagesLabel(pages)}'
            '${pages.isEmpty && reply['changed_pages'] == null ? '（未返回列表）' : ''}';
        _statusIsError = false;
        _status = '基线读取完成（只读，未复位、未擦除）。'
            '擦除时请手工输入认证基线，不要复制此值。';
      });
    } on PlatformException catch (error) {
      _fail('读取基线失败：${error.message ?? error.code}');
    } on FormatException catch (error) {
      _fail('读取基线失败：${error.message}');
    } catch (error) {
      if (!mounted) return;
      _fail('读取基线失败：$error');
    } finally {
      _finish();
    }
  }

  Future<void> _compare() async {
    if (_busy) return;
    final serial = _serialOf(_readSerial);
    if (serial == null) {
      _fail('请输入 12 位十六进制序列号后再比对。');
      return;
    }
    setState(() {
      _compareText = null;
    });
    _start('正在以只读方式比对 A7 Flash；不复位、不清除…');
    try {
      final reply = await workshopUsbChannel.invokeMapMethod<String, Object?>(
            'a7LabCompare',
            {'serial': serial},
          ) ??
          const <String, Object?>{};
      final returned = _serialOfReply(reply, serial);
      final flash = _flashOf(reply);
      final pages = _changedPages(reply['changed_pages'], optional: false);
      if (!mounted) return;
      setState(() {
        _compareText = '序列号：$returned\n'
            'Flash SHA-256：$flash\n'
            '${_pagesLabel(pages)}'
            '${pages.isEmpty ? '' : '（共 ${pages.length} 页）'}';
        _statusIsError = false;
        _status = '比对完成（只读，未复位、未擦除）。';
      });
    } on PlatformException catch (error) {
      _fail('比对失败：${error.message ?? error.code}');
    } on FormatException catch (error) {
      _fail('比对失败：${error.message}');
    } catch (error) {
      if (!mounted) return;
      _fail('比对失败：$error');
    } finally {
      _finish();
    }
  }

  Future<void> _confirmErase() async {
    if (_busy || _eraseStopped) return;
    final serial = _serialOf(_eraseSerial);
    final sha = _eraseSha.text.trim().toLowerCase();
    final page = _pageOf(_erasePage.text);
    final profile = _profile;
    if (serial == null) {
      _fail('请输入擦除目标的 12 位十六进制序列号。');
      return;
    }
    if (serial == _currentWatchSerial) {
      _fail('$serial 是当前使用的手表，永不作为擦除目标。');
      return;
    }
    if (!_sha256Pattern.hasMatch(sha)) {
      _fail('请手工输入 64 位认证基线 SHA-256（不会自动填入）。');
      return;
    }
    if (page == null) {
      _fail('请输入 10–116 的擦除页号。');
      return;
    }
    if (profile == null) {
      _fail('请选择擦除 profile（rom 或 guard50）。');
      return;
    }
    if (!mounted) return;

    final confirmed = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (context) => AlertDialog(
        title: const Text('擦除一页 A7 Flash？'),
        content: Text(
          '序列号：$serial\n页：$page\nProfile：$profile\n'
          '认证基线 SHA-256：$sha\n\n'
          '仅限原生端已显式登记的一次性测试手表。'
          '本次只发送一次页擦除并回读空白状态；'
          '不会自动重试、不会整片恢复、不会操作 208F398D4834。',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('擦除此页'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted || _busy || _eraseStopped) return;
    await _erase(
      serial: serial,
      page: page,
      baselineSha256: sha,
      profile: profile,
    );
  }

  Future<void> _erase({
    required String serial,
    required int page,
    required String baselineSha256,
    required String profile,
  }) async {
    _start('正在擦除 $serial 第 $page 页（$profile）；请勿断开 USB…');
    try {
      final reply = await workshopUsbChannel.invokeMapMethod<String, Object?>(
            'a7LabErase',
            {
              'serial': serial,
              'page': page,
              'baseline_sha256': baselineSha256,
              'profile': profile,
            },
          ) ??
          const <String, Object?>{};
      final returned = _serialOfReply(reply, serial);
      if (reply['page'] != page || reply['profile'] != profile) {
        throw const FormatException('原生端返回的页号或 profile 与请求不一致。');
      }
      if (reply['blank'] != true) {
        throw const FormatException('擦除后回读未确认空白。');
      }
      if (!mounted) return;
      setState(() {
        _eraseStopped = true;
        _statusIsError = false;
        _status = '已擦除 $returned 第 $page 页（$profile），'
            '空白回读通过。请先比对整片，再导出报告。';
      });
    } on PlatformException catch (error) {
      _stopErase('擦除未完成：${error.message ?? error.code}');
    } on FormatException catch (error) {
      _stopErase('擦除结果未确认：${error.message}');
    } catch (error) {
      _stopErase('擦除操作中断：$error');
    } finally {
      _finish();
    }
  }

  void _stopErase(String reason) {
    if (!mounted) return;
    setState(() {
      _eraseStopped = true;
      _statusIsError = true;
      _status = '$reason\n已停止，不会自动重试。'
          '请先导出报告；只有确认 ROM 已回到空闲后，才执行只读比对。';
    });
  }

  Future<void> _copyReport() async {
    if (_busy) return;
    setState(() => _reportText = null);
    _start('正在生成诊断报告…');
    try {
      final reply = await workshopUsbChannel.invokeMapMethod<String, Object?>(
            'a7LabReport',
          ) ??
          const <String, Object?>{};
      final report = reply['report'];
      if (report is! String || report.trim().isEmpty) {
        throw const FormatException('原生端未返回报告文本。');
      }
      if (!mounted) return;
      setState(() => _reportText = report);
      try {
        await Clipboard.setData(ClipboardData(text: report));
      } catch (error) {
        if (!mounted) return;
        setState(() {
          _statusIsError = true;
          _status = '已获取报告，但写入剪贴板失败：$error';
        });
        return;
      }
      if (!mounted) return;
      setState(() {
        _statusIsError = false;
        _status = '诊断报告已复制到剪贴板（${report.length} 字符）。';
      });
    } on PlatformException catch (error) {
      _fail('导出报告失败：${error.message ?? error.code}');
    } on FormatException catch (error) {
      _fail('导出报告失败：${error.message}');
    } catch (error) {
      if (!mounted) return;
      _fail('导出报告失败：$error');
    } finally {
      _finish();
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final locked = _busy || _eraseStopped;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          'A7 OTG 页擦除实验（仅 Debug）',
          style: theme.textTheme.titleSmall,
        ),
        const SizedBox(height: 4),
        Text(
          '仅用于原生端显式登记的一次性测试手表；当前 208F398D4834 '
          '永不作为擦除目标。所有命令都由按键显式触发，不会自动执行。',
          style: theme.textTheme.bodySmall,
        ),
        const SizedBox(height: 4),
        Text(
          '基线与比对只读取已枚举的空闲 ROM，也可在已登记手表上以只读方式运行，'
          '不复位、不清除。页擦除仅限已登记测试手表，并在独立确认后发送一次。',
          style: theme.textTheme.bodySmall,
        ),
        const SizedBox(height: 12),
        Text('只读基线 / 比对', style: theme.textTheme.labelLarge),
        const SizedBox(height: 8),
        TextField(
          key: const Key('a7-lab-read-serial'),
          controller: _readSerial,
          enabled: !_busy,
          decoration: const InputDecoration(
            labelText: '手表序列号（12 位十六进制）',
          ),
          onChanged: (_) => setState(() {
            _baselineText = null;
            _compareText = null;
          }),
        ),
        const SizedBox(height: 8),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            OutlinedButton.icon(
              key: const Key('a7-lab-baseline'),
              onPressed: _busy ? null : _baseline,
              icon: const Icon(Icons.download_outlined, size: 18),
              label: const Text('读取只读基线'),
            ),
            OutlinedButton.icon(
              key: const Key('a7-lab-compare'),
              onPressed: _busy ? null : _compare,
              icon: const Icon(Icons.compare_arrows, size: 18),
              label: const Text('只读比对'),
            ),
          ],
        ),
        if (_baselineText case final text?) ...[
          const SizedBox(height: 8),
          SelectableText(text, key: const Key('a7-lab-baseline-result')),
        ],
        if (_compareText case final text?) ...[
          const SizedBox(height: 8),
          SelectableText(text, key: const Key('a7-lab-compare-result')),
        ],
        const SizedBox(height: 12),
        const Divider(),
        const SizedBox(height: 4),
        Text('单页擦除（显式登记测试表）', style: theme.textTheme.titleSmall),
        const SizedBox(height: 4),
        Text(
          '序列号、认证基线 SHA-256、页号和 profile 都必须手工填写；'
          '不会从上面的只读结果自动填入。',
          style: theme.textTheme.bodySmall,
        ),
        const SizedBox(height: 8),
        TextField(
          key: const Key('a7-lab-erase-serial'),
          controller: _eraseSerial,
          enabled: !locked,
          decoration: const InputDecoration(
            labelText: '擦除目标序列号（12 位十六进制）',
          ),
        ),
        const SizedBox(height: 8),
        TextField(
          key: const Key('a7-lab-erase-sha'),
          controller: _eraseSha,
          enabled: !locked,
          decoration: const InputDecoration(
            labelText: '认证基线 SHA-256（手工输入，不自动填入）',
          ),
        ),
        const SizedBox(height: 8),
        TextField(
          key: const Key('a7-lab-erase-page'),
          controller: _erasePage,
          enabled: !locked,
          keyboardType: TextInputType.number,
          decoration: const InputDecoration(
            labelText: '页号（10–116）',
          ),
        ),
        const SizedBox(height: 8),
        Align(
          alignment: Alignment.centerLeft,
          child: SegmentedButton<String>(
            key: const Key('a7-lab-profile'),
            segments: const [
              ButtonSegment(value: 'rom', label: Text('rom')),
              ButtonSegment(value: 'guard50', label: Text('guard50')),
            ],
            selected: _profile == null ? const <String>{} : {_profile!},
            emptySelectionAllowed: true,
            onSelectionChanged: locked
                ? null
                : (values) => setState(
                      () => _profile = values.isEmpty ? null : values.first,
                    ),
          ),
        ),
        const SizedBox(height: 8),
        FilledButton.icon(
          key: const Key('a7-lab-erase'),
          onPressed: locked ? null : _confirmErase,
          icon: const Icon(Icons.delete_outline, size: 18),
          label: Text(
            _eraseStopped ? '擦除已停止（不重试）' : '擦除此页（需再次确认）',
          ),
        ),
        const SizedBox(height: 12),
        SelectableText(
          _status,
          key: const Key('a7-lab-status'),
          style: _statusIsError
              ? theme.textTheme.bodySmall
                  ?.copyWith(color: theme.colorScheme.error)
              : theme.textTheme.bodySmall,
        ),
        const SizedBox(height: 12),
        const Divider(),
        const SizedBox(height: 4),
        Text('诊断报告', style: theme.textTheme.titleSmall),
        const SizedBox(height: 4),
        Text(
          '仅从此处显式导出文本报告；前面的操作失败后仍可复制。',
          style: theme.textTheme.bodySmall,
        ),
        const SizedBox(height: 8),
        OutlinedButton.icon(
          key: const Key('a7-lab-report'),
          onPressed: _busy ? null : _copyReport,
          icon: const Icon(Icons.copy_all, size: 18),
          label: const Text('复制诊断报告到剪贴板'),
        ),
        if (_reportText case final text?) ...[
          const SizedBox(height: 8),
          SelectableText(text, key: const Key('a7-lab-report-result')),
        ],
      ],
    );
  }
}
