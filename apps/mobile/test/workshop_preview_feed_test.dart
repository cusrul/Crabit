import 'dart:typed_data';

import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_preview_feed.dart';
import 'package:flutter_test/flutter_test.dart';

class _Preview extends Fake implements WorkshopPreview {
  final events = <String>[];

  @override
  void send(String event) => events.add(event);
}

Uint8List _frame(int value) => Uint8List(1024)..[0] = value;

void main() {
  test(
    'feed serves only the latest accepted frame and advances generations',
    () {
      final preview = _Preview();
      final feed = WorkshopPreviewFeed();
      expect(feed.interactive, isFalse);
      expect(feed.generation, 0);
      expect(feed.copyFrame(), isNull);

      feed.accept(preview, _frame(0x80));
      expect(feed.interactive, isTrue);
      expect(feed.generation, 1);
      final first = feed.copyFrame()!;
      expect(first[0], 0x80);
      first[0] = 0;
      expect(feed.frame![0], 0x80, reason: 'callers cannot mutate the feed');

      feed.update(preview, _frame(0x40));
      expect(feed.generation, 2);
      expect(feed.copyFrame()![0], 0x40);
      expect(preview.events, isEmpty, reason: 'frames are not input events');

      feed.clear(preview);
      expect(feed.interactive, isFalse);
      expect(feed.generation, 3);
      expect(feed.copyFrame(), isNull);
      feed.clear(preview);
      expect(feed.generation, 3, reason: 'repeated clear is inert');
    },
  );

  testWidgets('model keys confirm briefly and return once when held', (
    tester,
  ) async {
    final preview = _Preview();
    final feed = WorkshopPreviewFeed()..accept(preview, _frame(0x01));

    feed.button(0, 1);
    feed.button(0, 0);
    feed.button(1, 1);
    feed.button(1, -1);
    expect(preview.events, ['UP', 'DOWN']);

    feed.button(2, 1);
    await tester.pump(const Duration(milliseconds: 400));
    feed.button(2, 0);
    expect(preview.events, ['UP', 'DOWN', 'OK']);

    feed.button(2, 1);
    await tester.pump(const Duration(milliseconds: 800));
    expect(
      preview.events,
      ['UP', 'DOWN', 'OK'],
      reason: 'the STM32 threshold is strictly greater than 800 ms',
    );
    await tester.pump(const Duration(milliseconds: 1));
    expect(preview.events, ['UP', 'DOWN', 'OK', 'BACK']);
    feed.button(2, 0);
    await tester.pump(const Duration(seconds: 1));
    expect(
        preview.events,
        [
          'UP',
          'DOWN',
          'OK',
          'BACK',
        ],
        reason: 'a long release must not emit a second short OK');

    feed.button(2, 1);
    await tester.pump(const Duration(milliseconds: 200));
    feed.button(2, -1);
    await tester.pump(const Duration(seconds: 2));
    expect(
        preview.events,
        [
          'UP',
          'DOWN',
          'OK',
          'BACK',
        ],
        reason: 'a cancelled OK emits no ghost event');

    feed.button(2, 1);
    feed.button(2, 1);
    await tester.pump(const Duration(milliseconds: 900));
    expect(preview.events, ['UP', 'DOWN', 'OK', 'BACK', 'BACK']);
    feed.dispose();
  });

  testWidgets('clearing the feed cancels a held OK and drops stale events', (
    tester,
  ) async {
    final preview = _Preview();
    final feed = WorkshopPreviewFeed()..accept(preview, _frame(0x01));
    feed.button(2, 1);
    feed.clear(preview);
    await tester.pump(const Duration(seconds: 2));
    expect(preview.events, isEmpty);

    feed.button(2, 0);
    feed.button(0, 1);
    expect(preview.events, isEmpty, reason: 'no accepted preview remains');
  });
}
