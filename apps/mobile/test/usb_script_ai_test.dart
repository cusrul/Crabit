import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/core/scripts/deepseek_script_client.dart';
import 'package:crabit_watch_app/core/scripts/usb_script.dart';
import 'package:crabit_watch_app/core/scripts/usb_script_repository.dart';
import 'package:crabit_watch_app/core/usb/usb_device_gateway.dart';
import 'package:crabit_watch_app/core/usb/usb_script_protocol.dart';
import 'package:crabit_watch_app/presentation/pages/tools/badusb_page.dart';

import 'support/memory_deepseek_key_store.dart';

class MemoryRepository implements UsbScriptRepository {
  final List<UsbScript> scripts = [];

  @override
  Future<List<UsbScript>> load() async => [...scripts];

  @override
  Future<void> save(UsbScript script) async {
    final index = scripts.indexWhere((item) => item.id == script.id);
    if (index < 0) {
      scripts.add(script);
    } else {
      scripts[index] = script;
    }
  }

  @override
  Future<void> delete(String id) async {
    scripts.removeWhere((item) => item.id == id);
  }

  @override
  Future<UsbScriptRemoteResult> applyRemote(UsbScriptRemoteEdit edit) async {
    throw UnimplementedError(
        'remote edits are covered by HiveUsbScriptRepository tests');
  }
}

class FakeAi implements ScriptWritingClient {
  int calls = 0;
  String? key;
  String? model;
  List<DeepSeekMessage> messages = const [];

  @override
  Future<String> write({
    required String model,
    required String apiKey,
    required List<DeepSeekMessage> messages,
    DeepSeekCancelToken? cancelToken,
  }) async {
    calls++;
    this.model = model;
    key = apiKey;
    this.messages = messages;
    return '说明\n```usbscript\nDELAY 3000\nSTRING hello\n```';
  }
}

class SlowAi implements ScriptWritingClient {
  DeepSeekCancelToken? token;
  final _reply = Completer<String>();

  @override
  Future<String> write({
    required String model,
    required String apiKey,
    required List<DeepSeekMessage> messages,
    DeepSeekCancelToken? cancelToken,
  }) {
    token = cancelToken;
    return _reply.future;
  }

  void finish() {
    if (!_reply.isCompleted) _reply.complete('```\nUP\n```');
  }
}

class SequenceAi implements ScriptWritingClient {
  final replies = <String>[];
  final requests = <List<DeepSeekMessage>>[];
  Completer<String>? pending;

  @override
  Future<String> write({
    required String model,
    required String apiKey,
    required List<DeepSeekMessage> messages,
    DeepSeekCancelToken? cancelToken,
  }) async {
    requests.add(List.of(messages));
    return pending == null ? replies.removeAt(0) : pending!.future;
  }
}

class RecordingGateway implements UsbDeviceGateway {
  final commands = <String>[];

  @override
  bool get isProductReady => true;

  @override
  Future<UsbDeviceReply> request(String command) {
    commands.add(command);
    throw StateError('unexpected device call');
  }
}

class ReconnectingGateway extends RecordingGateway
    implements SessionUsbDeviceGateway {
  int epoch = 1;

  @override
  int get sessionRevision => epoch;
  @override
  int? get readyEpoch => epoch;
  @override
  UsbKeyboardCapability get keyboardCapability =>
      UsbKeyboardCapability.standardV1;
  @override
  Future<UsbKeyboardCapability> discoverKeyboardCapability() async =>
      keyboardCapability;
}

Future<FakeAi> _openAiTab(
  WidgetTester tester, {
  required MemoryDeepSeekKeyStore store,
}) async {
  tester.view.physicalSize = const Size(1280, 1200);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  final ai = FakeAi();
  await tester.pumpWidget(MaterialApp(
    home: BadUsbPage(
      repository: MemoryRepository(),
      aiClient: ai,
      aiKeyStore: store,
    ),
  ));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const ValueKey('usb-ai-settings-toggle')));
  await tester.pumpAndSettle();
  return ai;
}

void main() {
  testWidgets('AI proposal from before reconnect cannot replace draft',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final gateway = ReconnectingGateway();
    final ai = SequenceAi()..pending = Completer<String>();
    await tester.pumpWidget(MaterialApp(
        home: BadUsbPage(
      repository: MemoryRepository(),
      gateway: gateway,
      aiClient: ai,
      aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    final sandbox = find.byKey(const ValueKey('usb-ai-sandbox'));
    await tester.enterText(sandbox, 'STRING previous');
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'Press Win');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pump();
    expect(ai.requests, hasLength(1));
    expect(ai.requests.single.first.content, contains('standard-v1'));
    gateway.epoch++;
    ai.pending!.complete('```usbscript\nGUI\n```');
    await tester.pumpAndSettle();
    expect(tester.widget<TextField>(sandbox).controller!.text, 'STRING previous');
    expect(find.textContaining('建议未更新草稿'), findsOneWidget);
    expect(gateway.commands, isEmpty);
  });

  testWidgets('standalone GUI is rejected and Start alternative is accepted',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final gateway = RecordingGateway();
    final ai = SequenceAi()
      ..replies.addAll([
        '打开应用。\n\n\n```usbscript\nGUI\nSTRING QQ\nENTER\n```\n\n\n请检查。',
        '使用开始菜单。\n```usbscript\nCTRL ESC\nSTRING calculator\nENTER\n```',
      ]);
    await tester.pumpWidget(MaterialApp(
        home: BadUsbPage(
      repository: MemoryRepository(),
      gateway: gateway,
      aiClient: ai,
      aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    final sandbox = find.byKey(const ValueKey('usb-ai-sandbox'));
    await tester.enterText(sandbox, 'STRING previous');
    Future<void> send(String text) async {
      await tester.enterText(find.byKey(const ValueKey('usb-ai-prompt')), text);
      await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
      await tester.pumpAndSettle();
    }

    await send('打开 QQ');
    expect(tester.widget<TextField>(sandbox).controller!.text, 'STRING previous');
    expect(find.text('打开应用。\n\n请检查。'), findsOneWidget);
    expect(find.textContaining('不支持单独的 GUI'), findsOneWidget);
    expect(find.textContaining('已保留之前的 AI 草稿'), findsOneWidget);
    await send('打开计算器');
    expect(tester.widget<TextField>(sandbox).controller!.text,
        'CTRL ESC\nSTRING calculator\nENTER');
    expect(gateway.commands, isEmpty);
  });

  testWidgets('focused composer remains usable on narrow draft with keyboard',
      (tester) async {
    tester.view.physicalSize = const Size(390, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetViewInsets);
    final ai = FakeAi();
    await tester.pumpWidget(MaterialApp(
      builder: (context, child) => MediaQuery(
        data: MediaQuery.of(context)
            .copyWith(textScaler: const TextScaler.linear(1.6)),
        child: child!,
      ),
      home: BadUsbPage(
        repository: MemoryRepository(),
        gateway: RecordingGateway(),
        aiClient: ai,
        aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('草稿'));
    await tester.pumpAndSettle();
    final prompt = find.byKey(const ValueKey('usb-ai-prompt'));
    await tester.enterText(prompt, 'keep typing');
    await tester.pumpAndSettle();
    tester.view.viewInsets = const FakeViewPadding(bottom: 300);
    await tester.pumpAndSettle();
    final field = tester.widget<TextField>(prompt);
    expect(field.focusNode!.hasFocus, isTrue);
    expect(field.controller!.text, 'keep typing');
    expect(prompt.hitTestable(), findsOneWidget);
    final send = find.byKey(const ValueKey('usb-ai-generate'));
    expect(send.hitTestable(), findsOneWidget);
    expect(tester.getBottomLeft(send).dy, lessThanOrEqualTo(500));
    expect(tester.takeException(), isNull);
    await tester.tap(send);
    await tester.pumpAndSettle();
    expect(ai.calls, 1);
  });

  testWidgets('wide draft retains focus and actions above keyboard',
      (tester) async {
    tester.view.physicalSize = const Size(1200, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetViewInsets);
    await tester.pumpWidget(MaterialApp(
      builder: (context, child) => MediaQuery(
        data: MediaQuery.of(context)
            .copyWith(textScaler: const TextScaler.linear(1.6)),
        child: child!,
      ),
      home: BadUsbPage(
          repository: MemoryRepository(),
          gateway: RecordingGateway(),
          aiKeyStore: MemoryDeepSeekKeyStore('sk-test')),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    final editor = find.byKey(const ValueKey('usb-ai-sandbox'));
    await tester.enterText(editor, 'ENTER');
    await tester.pumpAndSettle();
    tester.view.viewInsets = const FakeViewPadding(bottom: 300);
    await tester.pumpAndSettle();
    expect(tester.widget<TextField>(editor).focusNode!.hasFocus, isTrue);
    expect(tester.getSize(editor).height, greaterThan(100));
    for (final key in ['usb-ai-save-copy', 'usb-ai-import']) {
      final button = find.byKey(ValueKey(key));
      expect(button.hitTestable(), findsOneWidget);
      expect(tester.getBottomLeft(button).dy, lessThanOrEqualTo(500));
    }
    expect(tester.takeException(), isNull);
  });

  testWidgets(
      'keyboard and large text keep draft actions reachable with settings open',
      (tester) async {
    tester.view.physicalSize = const Size(390, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetViewInsets);
    final gateway = RecordingGateway();
    final repository = MemoryRepository();
    await tester.pumpWidget(MaterialApp(
      builder: (context, child) => MediaQuery(
        data: MediaQuery.of(context)
            .copyWith(textScaler: const TextScaler.linear(1.6)),
        child: child!,
      ),
      home: BadUsbPage(
        repository: repository,
        gateway: gateway,
        aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-settings-toggle')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('草稿'));
    await tester.pumpAndSettle();
    final editor = find.byKey(const ValueKey('usb-ai-sandbox'));
    await tester.enterText(editor, 'ENTER');
    await tester.pumpAndSettle();
    tester.view.viewInsets = const FakeViewPadding(bottom: 300);
    await tester.pumpAndSettle();
    expect(tester.widget<TextField>(editor).focusNode!.hasFocus, isTrue);
    expect(tester.getSize(editor).height, greaterThan(100));
    expect(tester.getBottomLeft(editor).dy, lessThan(500));
    for (final key in ['usb-ai-save-copy', 'usb-ai-import']) {
      final button = find.byKey(ValueKey(key));
      expect(tester.getBottomLeft(button).dy, lessThanOrEqualTo(500));
      expect(button.hitTestable(), findsOneWidget);
    }
    expect(find.text('对话').hitTestable(), findsOneWidget);
    expect(find.byKey(const ValueKey('usb-ai-settings')), findsNothing);
    await tester.tap(find.text('对话'));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    await tester.tap(find.text('草稿'));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    await tester.tap(find.byKey(const ValueKey('usb-ai-save-copy')));
    await tester.pumpAndSettle();
    expect(find.text('保存到本地脚本库'), findsOneWidget);
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-import')));
    await tester.pumpAndSettle();
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-script-editor')))
            .controller!
            .text,
        'ENTER');
    expect(repository.scripts, isEmpty);
    expect(gateway.commands, isEmpty);
    expect(tester.takeException(), isNull);
  });

  for (final size in [const Size(1200, 800), const Size(390, 800)]) {
    testWidgets(
        'draft pane has a bounded editor and exactly two actions at $size',
        (tester) async {
      tester.view.physicalSize = size;
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      await tester.pumpWidget(MaterialApp(
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(context)
              .copyWith(textScaler: const TextScaler.linear(1.6)),
          child: child!,
        ),
        home: BadUsbPage(
          repository: MemoryRepository(),
          gateway: RecordingGateway(),
          aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
        ),
      ));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
      await tester.pumpAndSettle();
      if (size.width < 850) {
        await tester.tap(find.text('草稿'));
        await tester.pumpAndSettle();
      }
      final pane = find.byKey(const ValueKey('usb-ai-sandbox-pane'));
      final editor = find.byKey(const ValueKey('usb-ai-sandbox'));
      expect(find.descendant(of: pane, matching: find.byType(TextField)),
          findsOneWidget);
      expect(find.descendant(of: pane, matching: find.byType(OutlinedButton)),
          findsOneWidget);
      expect(find.descendant(of: pane, matching: find.byType(FilledButton)),
          findsOneWidget);
      expect(find.descendant(of: pane, matching: find.byType(TextButton)),
          findsNothing);
      expect(tester.widget<TextField>(editor).expands, isTrue);
      expect(tester.getSize(editor).height, greaterThan(100));
      final text = List.filled(30, 'STRING test').join('\n');
      await tester.enterText(editor, text);
      await tester.pump();
      expect(tester.widget<TextField>(editor).controller!.text, text);
      expect(
          tester.getBottomLeft(editor).dy,
          lessThanOrEqualTo(tester
              .getTopLeft(find.byKey(const ValueKey('usb-ai-save-copy')))
              .dy));
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets('empty draft is directly accessible without an AI request',
      (tester) async {
    tester.view.physicalSize = const Size(390, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final ai = FakeAi();
    final gateway = RecordingGateway();
    await tester.pumpWidget(MaterialApp(
        home: BadUsbPage(
      repository: MemoryRepository(),
      gateway: gateway,
      aiClient: ai,
      aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('草稿'));
    await tester.pumpAndSettle();
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-ai-sandbox')))
            .controller!
            .text,
        isEmpty);
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-sandbox')), 'ENTER');
    expect(ai.calls, 0);
    expect(gateway.commands, isEmpty);
  });

  testWidgets('pending suggestion stays separate from copy and import',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final repository = MemoryRepository()
      ..scripts
          .add(const UsbScript(id: 'original', title: '原脚本', body: 'ENTER'));
    final gateway = RecordingGateway();
    final ai = SequenceAi()
      ..replies.add('说明\n```usbscript\ninvalid pending\n```');
    await tester.pumpWidget(MaterialApp(
        home: BadUsbPage(
      repository: repository,
      gateway: gateway,
      aiClient: ai,
      aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
    )));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('编辑原脚本'));
    await tester.tap(find.text('编辑原脚本'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const ValueKey('usb-ai-sandbox')),
        'TAB\nDELAY 100\nSTRING hi');
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'change');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(find.text('说明'), findsOneWidget);
    expect(find.textContaining('```usbscript'), findsNothing);
    await tester.tap(find.byKey(const ValueKey('usb-ai-save-copy')));
    await tester.pumpAndSettle();
    await tester.enterText(find.widgetWithText(TextField, '脚本名称'), '副本');
    await tester.tap(find.descendant(
        of: find.byType(AlertDialog), matching: find.text('保存')));
    await tester.pumpAndSettle();
    expect(repository.scripts.length, 2);
    expect(repository.scripts.last.body, 'TAB\nDELAY 100\nSTRING hi');
    expect(repository.scripts.first.body, 'ENTER');
    await tester.tap(find.byKey(const ValueKey('usb-ai-import')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('脚本工作台'));
    await tester.pumpAndSettle();
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-script-editor')))
            .controller!
            .text,
        'ENTER');
    expect(find.text('更新本地脚本'), findsOneWidget);
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-import')));
    await tester.pumpAndSettle();
    await tester.tap(find.text('确认替换'));
    await tester.pumpAndSettle();
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-script-editor')))
            .controller!
            .text,
        'TAB\nDELAY 100\nSTRING hi');
    expect(find.text('保存到本地'), findsOneWidget);
    expect(repository.scripts.first.body, 'ENTER');
    expect(gateway.commands, isEmpty);
  });

  testWidgets('narrow draft remains directly accessible after reply',
      (tester) async {
    tester.view.physicalSize = const Size(390, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final ai = SequenceAi()..replies.add('说明\n```usbscript\nENTER\n```');
    final gateway = RecordingGateway();
    await tester.pumpWidget(MaterialApp(
        home: BadUsbPage(
      repository: MemoryRepository(),
      gateway: gateway,
      aiClient: ai,
      aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    expect(find.text('应用到工作台'), findsNothing);
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'change');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('usb-ai-view-changes')), findsNothing);
    expect(find.byKey(const ValueKey('usb-ai-sandbox')), findsNothing);
    await tester.tap(find.text('草稿'));
    await tester.pumpAndSettle();
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-ai-sandbox')))
            .controller!
            .text,
        'ENTER');
    expect(gateway.commands, isEmpty);
  });

  testWidgets('ordinary snippets and malformed proposals stay visible',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    const response = '示例\n```text\nENTER\n```\n'
        '```usbscript\nTAB\n```\n```usbscript\nSPACE\n```';
    final ai = SequenceAi()..replies.add(response);
    final gateway = RecordingGateway();
    await tester.pumpWidget(MaterialApp(
        home: BadUsbPage(
      repository: MemoryRepository(),
      gateway: gateway,
      aiClient: ai,
      aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-sandbox')), 'ENTER');
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'explain');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(find.text(response), findsOneWidget);
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-ai-sandbox')))
            .controller!
            .text,
        'ENTER');
    expect(gateway.commands, isEmpty);
  });

  testWidgets('nested example never replaces an existing AI draft',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    const response = '这是格式示例：\n````text\n```usbscript\nTAB\n```\n````';
    final gateway = RecordingGateway();
    await tester.pumpWidget(MaterialApp(
        home: BadUsbPage(
      repository: MemoryRepository(),
      gateway: gateway,
      aiClient: SequenceAi()..replies.add(response),
      aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
    )));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-sandbox')), 'ENTER');
    await tester.enterText(find.byKey(const ValueKey('usb-ai-prompt')), '解释格式');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(find.text(response), findsOneWidget);
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-ai-sandbox')))
            .controller!
            .text,
        'ENTER');
    expect(find.byKey(const ValueKey('usb-ai-view-changes')), findsNothing);
    expect(gateway.commands, isEmpty);
  });

  for (final size in [const Size(1200, 800), const Size(390, 800)]) {
    testWidgets('history scrolls independently with pinned composer at $size',
        (tester) async {
      tester.view.physicalSize = size;
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final ai = SequenceAi()
        ..replies.addAll(List.generate(
            6,
            (index) =>
                List.filled(index.isOdd ? 800 : 2, 'reply $index').join('\n')));
      final gateway = RecordingGateway();
      await tester.pumpWidget(MaterialApp(
        home: BadUsbPage(
          repository: MemoryRepository(),
          aiClient: ai,
          aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
          gateway: gateway,
        ),
      ));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
      await tester.pumpAndSettle();
      final composer = find.byKey(const ValueKey('usb-ai-composer'));
      final history = find.byKey(const ValueKey('usb-ai-history'));
      final historyController = tester.widget<ListView>(history).controller!;
      final composerTop = tester.getTopLeft(composer).dy;
      expect(tester.getBottomLeft(history).dy, lessThanOrEqualTo(composerTop));
      if (size.width < 850) {
        await tester.tap(find.text('草稿'));
        await tester.pumpAndSettle();
        expect(find.byKey(const ValueKey('usb-ai-sandbox')), findsOneWidget);
        expect(tester.getTopLeft(composer).dy, composerTop);
        await tester.tap(find.text('对话'));
        await tester.pumpAndSettle();
      } else {
        expect(find.byKey(const ValueKey('usb-ai-sandbox')), findsOneWidget);
      }
      Future<void> send(int index) async {
        await tester.enterText(
            find.byKey(const ValueKey('usb-ai-prompt')), 'message $index');
        await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
        await tester.pumpAndSettle();
        expect(tester.getTopLeft(composer).dy, composerTop);
      }

      await send(0);
      await send(1);
      expect(historyController.position.maxScrollExtent, greaterThan(100));
      expect(historyController.offset,
          closeTo(historyController.position.maxScrollExtent, 1));
      expect(find.textContaining('reply 1'), findsOneWidget);
      expect(
          tester
              .getBottomLeft(find.byKey(const ValueKey('usb-ai-history-end')))
              .dy,
          lessThanOrEqualTo(tester.getBottomLeft(history).dy));
      historyController.jumpTo(0);
      await tester.pumpAndSettle();
      await send(2);
      expect(historyController.offset, closeTo(0, 1));
      historyController.jumpTo(historyController.position.maxScrollExtent);
      await tester.pumpAndSettle();
      await send(3);
      expect(historyController.offset,
          closeTo(historyController.position.maxScrollExtent, 1));
      expect(find.textContaining('reply 3'), findsOneWidget);
      expect(
          tester
              .getBottomLeft(find.byKey(const ValueKey('usb-ai-history-end')))
              .dy,
          lessThanOrEqualTo(tester.getBottomLeft(history).dy));
      ai.pending = Completer<String>();
      await tester.enterText(
          find.byKey(const ValueKey('usb-ai-prompt')), 'while reading');
      await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
      await tester.pump();
      final heldOffset = historyController.offset;
      final gesture = await tester.startGesture(tester.getCenter(history));
      ai.pending!.complete(List.filled(800, 'held response').join('\n'));
      await tester.pumpAndSettle();
      expect(historyController.offset, closeTo(heldOffset, 1));
      await gesture.up();
      await tester.pumpAndSettle();
      expect(gateway.commands, isEmpty);
      if (size.width < 850) {
        await tester.tap(find.byKey(const ValueKey('usb-ai-settings-toggle')));
        await tester.pumpAndSettle();
        tester.view.physicalSize = const Size(390, 520);
        await tester.pumpAndSettle();
        expect(tester.takeException(), isNull);
        expect(tester.getBottomLeft(composer).dy, lessThanOrEqualTo(520));
        expect(find.byKey(const ValueKey('usb-ai-prompt')), findsOneWidget);
      }
    });
  }

  testWidgets('arbitrary marked text remains confined to sandbox',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final ai = SequenceAi()..replies.add('```usbscript\narbitrary text\n```');
    final gateway = RecordingGateway();
    final repository = MemoryRepository();
    await tester.pumpWidget(MaterialApp(
      home: BadUsbPage(
        repository: repository,
        aiClient: ai,
        aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
        gateway: gateway,
      ),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.byKey(const ValueKey('usb-script-editor')), 'TAB');
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const ValueKey('usb-ai-prompt')), 'demo');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(find.textContaining('建议未更新草稿'), findsWidgets);
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-ai-sandbox')))
            .controller!
            .text,
        isEmpty);
    expect(find.byKey(const ValueKey('usb-ai-save')), findsNothing);
    await tester.tap(find.text('脚本工作台'));
    await tester.pumpAndSettle();
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-script-editor')))
            .controller!
            .text,
        'TAB');
    expect(repository.scripts, isEmpty);
    expect(gateway.commands, isEmpty);
  });

  testWidgets('chat, automatic update and stale proposal stay local',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final ai = SequenceAi()
      ..replies.addAll([
        'This is an explanation only.',
        'A change:\n```usbscript\nSTRING hello\n```',
        'The draft types hello.',
      ]);
    final gateway = RecordingGateway();
    await tester.pumpWidget(MaterialApp(
      home: BadUsbPage(
        repository: MemoryRepository(),
        aiClient: ai,
        aiKeyStore: MemoryDeepSeekKeyStore('sk-test'),
        gateway: gateway,
      ),
    ));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.byKey(const ValueKey('usb-script-editor')), 'STRING manual');
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-sandbox')), 'ENTER');
    Future<void> send(String text) async {
      final prompt = find.byKey(const ValueKey('usb-ai-prompt'));
      await tester.ensureVisible(prompt);
      await tester.enterText(prompt, text);
      await tester.ensureVisible(find.byKey(const ValueKey('usb-ai-generate')));
      await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
      await tester.pumpAndSettle();
    }

    await send('explain');
    expect(find.text('This is an explanation only.'), findsOneWidget);
    expect(find.byKey(const ValueKey('usb-ai-apply')), findsNothing);
    expect(find.text('ENTER'), findsWidgets);
    await send('change');
    expect(ai.requests.last.first.content, contains('ENTER'));
    expect(
        ai.requests.last
            .any((m) => m.content == 'This is an explanation only.'),
        isTrue);
    final sandbox = tester
        .widget<TextField>(find.byKey(const ValueKey('usb-ai-sandbox')))
        .controller!;
    sandbox.selection = const TextSelection.collapsed(offset: 0);
    await tester.pump();
    expect(find.byKey(const ValueKey('usb-ai-apply')), findsNothing);
    expect(sandbox.text, 'STRING hello');
    await send('explain the current draft');
    expect(ai.requests.last.first.content, contains('STRING hello'));
    expect(find.text('The draft types hello.'), findsOneWidget);
    ai.pending = Completer<String>();
    final prompt = find.byKey(const ValueKey('usb-ai-prompt'));
    await tester.ensureVisible(prompt);
    await tester.enterText(prompt, 'another change');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pump();
    await tester.enterText(find.byKey(const ValueKey('usb-ai-sandbox')), 'TAB');
    ai.pending!.complete('```usbscript\nSPACE\n```');
    await tester.pumpAndSettle();
    expect(sandbox.text, 'TAB');
    expect(find.textContaining('请求期间草稿已改变'), findsWidgets);
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-sandbox')), 'ENTER');
    await tester.pump();
    expect(sandbox.text, 'ENTER');
    await tester.tap(find.text('脚本工作台'));
    await tester.pumpAndSettle();
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-script-editor')))
            .controller!
            .text,
        'STRING manual');
    expect(gateway.commands, isEmpty);
  });

  testWidgets('key operations block editing and new requests until complete',
      (tester) async {
    final store = MemoryDeepSeekKeyStore()..writeGate = Completer<void>();
    final ai = await _openAiTab(tester, store: store);
    await tester.enterText(find.byKey(const ValueKey('usb-ai-key')), 'sk-fake');
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'hello');
    await tester.tap(find.byKey(const ValueKey('usb-ai-key-remember')));
    await tester.pump();
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-ai-key')))
            .enabled,
        false);
    expect(
        tester
            .widget<FilledButton>(find.byKey(const ValueKey('usb-ai-generate')))
            .onPressed,
        isNull);
    store.writeGate!.complete();
    await tester.pumpAndSettle();
    store.deleteGate = Completer<void>();
    await tester.tap(find.byKey(const ValueKey('usb-ai-key-clear')));
    await tester.pump();
    expect(
        tester
            .widget<FilledButton>(find.byKey(const ValueKey('usb-ai-generate')))
            .onPressed,
        isNull);
    expect(ai.calls, 0);
    store.deleteGate!.complete();
    await tester.pumpAndSettle();
    expect(store.value, isNull);
  });

  testWidgets('AI updates sandbox without saving or running anything',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final repository = MemoryRepository();
    final ai = FakeAi();
    await tester.pumpWidget(MaterialApp(
      home: BadUsbPage(
        repository: repository,
        aiClient: ai,
        aiKeyStore: MemoryDeepSeekKeyStore(),
      ),
    ));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-settings-toggle')));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-key')), 'sk-session-only');
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), '打开窗口并输入 hello');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();

    expect(ai.calls, 1);
    expect(ai.key, 'sk-session-only');
    expect(ai.model, 'deepseek-flash');
    expect(find.text('说明'), findsOneWidget);
    expect(repository.scripts, isEmpty);

    expect(find.byKey(const ValueKey('usb-ai-apply')), findsNothing);
    expect(
        tester
            .widget<TextField>(find.byKey(const ValueKey('usb-ai-sandbox')))
            .controller!
            .text,
        'DELAY 3000\nSTRING hello');
    await tester.tap(find.text('脚本工作台'));
    await tester.pumpAndSettle();
    expect(
      tester
          .widget<TextField>(find.byKey(const ValueKey('usb-script-editor')))
          .controller!
          .text,
      isEmpty,
    );
    expect(repository.scripts, isEmpty);
  });

  testWidgets('an unremembered API key is not persisted', (tester) async {
    final store = MemoryDeepSeekKeyStore();
    await _openAiTab(tester, store: store);
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-key')), 'sk-session-only');
    await tester.pump();

    expect(store.value, isNull);
    expect(store.writes, 0);

    await tester.pumpWidget(const MaterialApp(home: SizedBox()));
    final ai = await _openAiTab(tester, store: store);
    expect(
      tester
          .widget<TextField>(find.byKey(const ValueKey('usb-ai-key')))
          .controller!
          .text,
      isEmpty,
    );
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'hello');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(ai.calls, 0);
    expect(find.byKey(const ValueKey('usb-ai-error')), findsOneWidget);
  });

  testWidgets('reopening with a saved key hides the input and reuses it',
      (tester) async {
    final store = MemoryDeepSeekKeyStore('sk-stored-fake');
    final first = await _openAiTab(tester, store: store);

    expect(find.byKey(const ValueKey('usb-ai-key')), findsNothing);
    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsOneWidget);
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'hello');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(first.key, 'sk-stored-fake');

    await tester.pumpWidget(const MaterialApp(home: SizedBox()));
    final second = await _openAiTab(tester, store: store);
    expect(find.byKey(const ValueKey('usb-ai-key')), findsNothing);
    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsOneWidget);
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'again');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(second.key, 'sk-stored-fake');
    expect(store.reads, 2);
  });

  testWidgets('remember writes the key only after opt-in and hides the input',
      (tester) async {
    final store = MemoryDeepSeekKeyStore();
    final ai = await _openAiTab(tester, store: store);
    expect(find.byKey(const ValueKey('usb-ai-key')), findsOneWidget);
    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsNothing);

    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-key')), ' sk-remember-me ');
    await tester.tap(find.byKey(const ValueKey('usb-ai-key-remember')));
    await tester.pumpAndSettle();

    expect(store.value, 'sk-remember-me');
    expect(store.writes, 1);
    expect(find.byKey(const ValueKey('usb-ai-key')), findsNothing);
    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsOneWidget);

    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'hello');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(ai.key, 'sk-remember-me');
  });

  testWidgets('clear removes the saved key and the in-memory copy',
      (tester) async {
    final store = MemoryDeepSeekKeyStore('sk-stored-fake');
    await _openAiTab(tester, store: store);
    await tester.tap(find.byKey(const ValueKey('usb-ai-key-clear')));
    await tester.pumpAndSettle();

    expect(store.value, isNull);
    expect(store.deletes, 1);
    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsNothing);
    expect(find.byKey(const ValueKey('usb-ai-key')), findsOneWidget);
    expect(
      tester
          .widget<TextField>(find.byKey(const ValueKey('usb-ai-key')))
          .controller!
          .text,
      isEmpty,
    );

    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'hello');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('usb-ai-error')), findsOneWidget);
  });

  testWidgets('replace stores the new key and does not expose the old one',
      (tester) async {
    final store = MemoryDeepSeekKeyStore('sk-old-fake');
    final ai = await _openAiTab(tester, store: store);
    await tester.tap(find.byKey(const ValueKey('usb-ai-key-replace')));
    await tester.pumpAndSettle();

    final field =
        tester.widget<TextField>(find.byKey(const ValueKey('usb-ai-key')));
    expect(field.controller!.text, isEmpty);
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-key')), 'sk-new-fake');
    await tester.tap(find.byKey(const ValueKey('usb-ai-key-remember')));
    await tester.pumpAndSettle();

    expect(store.value, 'sk-new-fake');
    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsOneWidget);
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'hello');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(ai.key, 'sk-new-fake');
  });

  testWidgets('a failed save keeps the typed key usable and replaceable',
      (tester) async {
    final store = MemoryDeepSeekKeyStore()..failWrite = true;
    final ai = await _openAiTab(tester, store: store);
    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-key')), 'sk-unsaved-fake');
    await tester.tap(find.byKey(const ValueKey('usb-ai-key-remember')));
    await tester.pumpAndSettle();

    expect(store.value, isNull);
    expect(store.writes, 1);
    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsNothing);
    expect(find.byKey(const ValueKey('usb-ai-key-error')), findsOneWidget);
    expect(
      tester
          .widget<TextField>(find.byKey(const ValueKey('usb-ai-key')))
          .controller!
          .text,
      'sk-unsaved-fake',
    );

    await tester.enterText(
        find.byKey(const ValueKey('usb-ai-prompt')), 'hello');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pumpAndSettle();
    expect(ai.key, 'sk-unsaved-fake');

    store.failWrite = false;
    await tester.tap(find.byKey(const ValueKey('usb-ai-key-remember')));
    await tester.pumpAndSettle();
    expect(store.value, 'sk-unsaved-fake');
    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsOneWidget);
  });

  testWidgets('a failed read shows the input with an honest notice',
      (tester) async {
    final store = MemoryDeepSeekKeyStore('sk-unreadable')..failRead = true;
    await _openAiTab(tester, store: store);

    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsNothing);
    expect(find.byKey(const ValueKey('usb-ai-key')), findsOneWidget);
    expect(find.byKey(const ValueKey('usb-ai-key-error')), findsOneWidget);
  });

  testWidgets('a failed clear keeps the stored key', (tester) async {
    final store = MemoryDeepSeekKeyStore('sk-stored-fake')..failDelete = true;
    await _openAiTab(tester, store: store);
    await tester.tap(find.byKey(const ValueKey('usb-ai-key-clear')));
    await tester.pumpAndSettle();

    expect(store.value, 'sk-stored-fake');
    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsOneWidget);
    expect(find.byKey(const ValueKey('usb-ai-key-error')), findsOneWidget);
  });

  testWidgets('a pending read does not flash an empty key input',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final gate = Completer<void>();
    final store = MemoryDeepSeekKeyStore()..readGate = gate;
    await tester.pumpWidget(MaterialApp(
      home: BadUsbPage(
        repository: MemoryRepository(),
        aiClient: FakeAi(),
        aiKeyStore: store,
      ),
    ));
    await tester.pump();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 300));
    await tester.pump(const Duration(milliseconds: 300));
    await tester.tap(find.byKey(const ValueKey('usb-ai-settings-toggle')));
    await tester.pump();

    expect(find.byKey(const ValueKey('usb-ai-key-loading')), findsOneWidget);
    expect(find.byKey(const ValueKey('usb-ai-key')), findsNothing);
    expect(find.byKey(const ValueKey('usb-ai-key-saved')), findsNothing);

    gate.complete();
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('usb-ai-key-loading')), findsNothing);
    expect(find.byKey(const ValueKey('usb-ai-key')), findsOneWidget);
  });

  testWidgets('the stop button cancels the in-flight generation',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 1200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final ai = SlowAi();
    await tester.pumpWidget(MaterialApp(
      home: BadUsbPage(
        repository: MemoryRepository(),
        aiClient: ai,
        aiKeyStore: MemoryDeepSeekKeyStore(),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-tab')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const ValueKey('usb-ai-settings-toggle')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const ValueKey('usb-ai-key')), 'sk-test');
    await tester.enterText(find.byKey(const ValueKey('usb-ai-prompt')), 'UP');
    await tester.tap(find.byKey(const ValueKey('usb-ai-generate')));
    await tester.pump();
    expect(ai.token, isNotNull);
    await tester.tap(find.byKey(const ValueKey('usb-ai-cancel')));
    await tester.pump();
    expect(ai.token!.cancelled, isTrue);
    ai.finish();
    await tester.pumpAndSettle();
  });
}
