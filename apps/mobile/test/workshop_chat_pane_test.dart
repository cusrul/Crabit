import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_chat_pane.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_runtime.dart';

class _Chat extends Fake implements WorkshopScopedChat {
  _Chat(this.messages);

  List<WorkshopChatMessage> messages;
  final sent = <String>[];
  Object? sendError;
  bool started = true;
  int messageCalls = 0;

  @override
  bool get chatStarted => started;

  @override
  Future<bool> startChat() async {
    started = true;
    return true;
  }

  @override
  Future<void> stopChat() async {
    started = false;
  }

  @override
  Future<List<WorkshopChatMessage>> chatMessages() async {
    messageCalls++;
    return List.of(messages);
  }

  @override
  Future<void> sendChat(String text) async {
    if (sendError case final error?) throw error;
    sent.add(text);
    messages = [
      ...messages,
      WorkshopChatMessage(role: 'user', text: text),
      const WorkshopChatMessage(role: 'assistant', text: '已更新界面。'),
    ];
  }
}

Widget _app(WorkshopScopedChat chat) => MaterialApp(
      home: Scaffold(body: WorkshopChatPane(chat: chat)),
    );

void main() {
  testWidgets('renders text messages and sends a trimmed prompt',
      (tester) async {
    final chat = _Chat([
      const WorkshopChatMessage(role: 'user', text: '把时钟调大'),
      const WorkshopChatMessage(role: 'assistant', text: '已完成。'),
    ]);
    await tester.pumpWidget(_app(chat));
    await tester.pump();

    expect(find.text('把时钟调大'), findsOneWidget);
    expect(find.text('已完成。'), findsOneWidget);

    await tester.enterText(
      find.byKey(const Key('workshop-chat-input')),
      '  把背景改成深色  ',
    );
    await tester.tap(find.byKey(const Key('workshop-chat-send')));
    await tester.pump();
    await tester.pump();

    expect(chat.sent, ['把背景改成深色']);
    expect(find.text('把背景改成深色'), findsOneWidget);
    expect(find.text('已更新界面。'), findsOneWidget);
    expect(
      tester
          .widget<TextField>(find.byKey(const Key('workshop-chat-input')))
          .controller!
          .text,
      isEmpty,
    );
  });

  testWidgets('shows a backend error and keeps the typed prompt',
      (tester) async {
    final chat = _Chat(const [])..sendError = StateError('后端拒绝了这条消息');
    await tester.pumpWidget(_app(chat));
    await tester.pump();

    await tester.enterText(
      find.byKey(const Key('workshop-chat-input')),
      '保留这段文字',
    );
    await tester.tap(find.byKey(const Key('workshop-chat-send')));
    await tester.pump();

    expect(find.textContaining('后端拒绝了这条消息'), findsOneWidget);
    expect(chat.sent, isEmpty);
    expect(
      tester
          .widget<TextField>(find.byKey(const Key('workshop-chat-input')))
          .controller!
          .text,
      '保留这段文字',
    );
  });

  testWidgets('stops polling messages after the chat is stopped',
      (tester) async {
    final chat = _Chat(const []);
    await tester.pumpWidget(_app(chat));
    await tester.pump();
    expect(chat.messageCalls, greaterThan(0));

    await tester.tap(find.byKey(const Key('workshop-chat-toggle')));
    await tester.pump();
    final afterStop = chat.messageCalls;

    await tester.pump(const Duration(seconds: 5));
    expect(chat.messageCalls, afterStop);
    expect(find.textContaining('Scoped chat is not running'), findsNothing);
  });

  testWidgets('stops and restarts the scoped chat from the header',
      (tester) async {
    final chat = _Chat(const []);
    await tester.pumpWidget(_app(chat));
    await tester.pump();

    await tester.tap(find.byKey(const Key('workshop-chat-toggle')));
    await tester.pump();
    expect(chat.chatStarted, isFalse);
    expect(find.text('OpenCode 创作已停止'), findsOneWidget);

    await tester.tap(find.byKey(const Key('workshop-chat-toggle')));
    await tester.pump();
    expect(chat.chatStarted, isTrue);
    expect(find.text('OpenCode 文字创作'), findsOneWidget);
  });
}
