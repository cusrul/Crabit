import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_chat_proposal.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_runtime.dart';

const _digest =
    'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
const _proposal = WorkshopChatProposal(
  id: '0123456789abcdef0123456789abcdef',
  tag: 'local-0.3.0-local.1a2b3c4d',
  manifestSha256: _digest,
);

class _Proposals extends Fake implements WorkshopChatProposals {
  _Proposals({this.current});

  WorkshopChatProposal? current;
  final opened = <String>[];
  final rejected = <String>[];
  int pendingCalls = 0;
  Object? pendingError;
  Object? openError;
  Completer<WorkshopChatRelease>? openGate;
  WorkshopChatRelease release = const WorkshopChatRelease(
    tag: 'local-0.3.0-local.1a2b3c4d',
    manifestSha256: _digest,
    zipBase64: 'emlw',
    bytes: 3,
  );

  @override
  Future<WorkshopChatProposal?> pendingChatProposal() async {
    pendingCalls++;
    if (pendingError case final error?) throw error;
    return current;
  }

  @override
  Future<WorkshopChatRelease> openChatProposal(String id) async {
    opened.add(id);
    if (openError case final error?) throw error;
    final gate = openGate;
    if (gate != null) {
      final value = await gate.future;
      current = null;
      return value;
    }
    current = null;
    return release;
  }

  @override
  Future<void> rejectChatProposal(String id) async {
    rejected.add(id);
    current = null;
  }
}

Widget _app(
  WorkshopChatProposals proposals, {
  bool enabled = true,
  Future<void> Function(WorkshopChatRelease release)? onOpen,
}) =>
    MaterialApp(
      home: Scaffold(
        body: WorkshopChatProposalCard(
          proposals: proposals,
          enabled: enabled,
          onOpen: onOpen,
        ),
      ),
    );

void main() {
  testWidgets('an enabled card polls but never opens or writes by itself',
      (tester) async {
    final proposals = _Proposals(current: _proposal);
    final opened = <WorkshopChatRelease>[];
    await tester.pumpWidget(
      _app(proposals, onOpen: (release) async => opened.add(release)),
    );
    await tester.pump();

    expect(proposals.pendingCalls, 1);
    expect(find.byKey(const Key('workshop-chat-proposal')), findsOneWidget);
    expect(find.text(_proposal.tag), findsOneWidget);
    expect(find.textContaining(_digest), findsOneWidget);
    expect(proposals.opened, isEmpty);
    expect(opened, isEmpty);
  });

  testWidgets('opening only after the tap hands over the exact cached release',
      (tester) async {
    final proposals = _Proposals(current: _proposal);
    final opened = <WorkshopChatRelease>[];
    await tester.pumpWidget(
      _app(proposals, onOpen: (release) async => opened.add(release)),
    );
    await tester.pump();

    await tester.tap(find.byKey(const Key('workshop-chat-proposal-open')));
    await tester.pump();
    await tester.pump();

    expect(proposals.opened, [_proposal.id]);
    expect(opened, hasLength(1));
    expect(opened.single.tag, _proposal.tag);
    expect(opened.single.manifestSha256, _digest);
    expect(find.byKey(const Key('workshop-chat-proposal')), findsNothing);
  });

  testWidgets('a non-Android surface disables opening without calling anything',
      (tester) async {
    final proposals = _Proposals(current: _proposal);
    await tester.pumpWidget(_app(proposals));
    await tester.pump();

    expect(find.textContaining('Android'), findsOneWidget);
    final button = tester.widget<FilledButton>(
      find.byKey(const Key('workshop-chat-proposal-open')),
    );
    expect(button.onPressed, isNull);
    expect(proposals.opened, isEmpty);
  });

  testWidgets('rejecting consumes the proposal without opening it',
      (tester) async {
    final proposals = _Proposals(current: _proposal);
    var opens = 0;
    await tester.pumpWidget(_app(proposals, onOpen: (_) async => opens++));
    await tester.pump();

    await tester.tap(find.byKey(const Key('workshop-chat-proposal-reject')));
    await tester.pump();
    await tester.pump();

    expect(proposals.rejected, [_proposal.id]);
    expect(proposals.opened, isEmpty);
    expect(opens, 0);
    expect(find.byKey(const Key('workshop-chat-proposal')), findsNothing);
  });

  testWidgets('a disabled card does not poll or show a stale proposal',
      (tester) async {
    final proposals = _Proposals(current: _proposal);
    await tester.pumpWidget(_app(proposals, enabled: false));
    await tester.pump(const Duration(seconds: 5));

    expect(proposals.pendingCalls, 0);
    expect(find.byKey(const Key('workshop-chat-proposal')), findsNothing);
  });

  testWidgets('a stop during open never launches the writer', (tester) async {
    final proposals = _Proposals(current: _proposal);
    proposals.openGate = Completer<WorkshopChatRelease>();
    var opens = 0;
    await tester.pumpWidget(_app(proposals, onOpen: (_) async => opens++));
    await tester.pump();

    await tester.tap(find.byKey(const Key('workshop-chat-proposal-open')));
    await tester.pump();
    expect(proposals.opened, [_proposal.id]);

    await tester.pumpWidget(
      _app(proposals, enabled: false, onOpen: (_) async => opens++),
    );
    await tester.pump();
    proposals.openGate!.complete(proposals.release);
    await tester.pump();
    await tester.pump();

    expect(opens, 0);
    expect(find.byKey(const Key('workshop-chat-proposal')), findsNothing);
  });

  testWidgets('a replaced runtime during open never launches the writer',
      (tester) async {
    final first = _Proposals(current: _proposal);
    first.openGate = Completer<WorkshopChatRelease>();
    final second = _Proposals();
    var opens = 0;
    await tester.pumpWidget(_app(first, onOpen: (_) async => opens++));
    await tester.pump();

    await tester.tap(find.byKey(const Key('workshop-chat-proposal-open')));
    await tester.pump();
    expect(first.opened, [_proposal.id]);

    await tester.pumpWidget(_app(second, onOpen: (_) async => opens++));
    await tester.pump();
    first.openGate!.complete(first.release);
    await tester.pump();
    await tester.pump();

    expect(opens, 0);
    expect(find.textContaining('会话已更换'), findsOneWidget);
  });

  testWidgets('a failed open shows the error and keeps the proposal',
      (tester) async {
    final proposals = _Proposals(current: _proposal)
      ..openError = StateError('提案已过期');
    await tester.pumpWidget(_app(proposals, onOpen: (_) async {}));
    await tester.pump();

    await tester.tap(find.byKey(const Key('workshop-chat-proposal-open')));
    await tester.pump();
    await tester.pump();

    expect(find.textContaining('提案已过期'), findsOneWidget);
    expect(find.byKey(const Key('workshop-chat-proposal')), findsOneWidget);
  });
}
