import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/local_sdk_preview_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_preview_feed.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_watch_surface.dart';

void main() {
  testWidgets('a failed 3D model offers retry instead of a 2D frame',
      (tester) async {
    final feed = WorkshopPreviewFeed();
    addTearDown(feed.dispose);
    var attempts = 0;

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: AspectRatio(
          aspectRatio: 1.6,
          child: WorkshopWatchSurface(
            feed: feed,
            loading: const WorkshopWatchLoading(),
            modelBuilder: (context, onFailed) {
              attempts++;
              return Center(
                child: TextButton(
                  key: const Key('fake-model-fail'),
                  onPressed: () => onFailed('模型加载失败 $attempts'),
                  child: Text('模型 $attempts'),
                ),
              );
            },
          ),
        ),
      ),
    ));

    expect(find.text('模型 1'), findsOneWidget);
    await tester.tap(find.byKey(const Key('fake-model-fail')));
    await tester.pump();

    expect(find.text('3D 手表预览暂不可用'), findsOneWidget);
    expect(find.textContaining('模型加载失败 1'), findsOneWidget);
    expect(find.text('模型 1'), findsNothing);
    expect(
      find.byWidgetPredicate(
        (widget) =>
            widget is CustomPaint && widget.painter is LocalSdkOledPainter,
      ),
      findsNothing,
    );

    await tester.tap(find.byKey(const Key('workshop-preview-retry')));
    await tester.pump();

    expect(attempts, 2);
    expect(find.text('模型 2'), findsOneWidget);
    expect(find.text('3D 手表预览暂不可用'), findsNothing);
  });

  testWidgets('failure panel fits a small scaled viewport', (tester) async {
    tester.view.physicalSize = const Size(320, 200);
    tester.view.devicePixelRatio = 1;
    tester.platformDispatcher.textScaleFactorTestValue = 1.3;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
    final feed = WorkshopPreviewFeed();
    addTearDown(feed.dispose);

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: WorkshopWatchSurface(
          feed: feed,
          loading: const WorkshopWatchLoading(),
          modelBuilder: (context, onFailed) => Center(
            child: TextButton(
              key: const Key('fake-model-fail'),
              onPressed: () => onFailed('模型加载失败，请检查 3D 预览设置'),
              child: const Text('模型'),
            ),
          ),
        ),
      ),
    ));
    await tester.tap(find.byKey(const Key('fake-model-fail')));
    await tester.pump();

    expect(tester.takeException(), isNull);
    expect(find.text('3D 手表预览暂不可用'), findsOneWidget);
    expect(find.byKey(const Key('workshop-preview-retry')), findsOneWidget);
  });

  testWidgets('idle model mounts with a dark screen and no duplicate pad',
      (tester) async {
    final feed = WorkshopPreviewFeed()..showBlack();
    addTearDown(feed.dispose);
    await tester.pumpWidget(MaterialApp(
      home: WorkshopWatchSurface(
        feed: feed,
        loading: const WorkshopWatchLoading(),
        modelBuilder: (_, __) => const Text('idle model'),
      ),
    ));
    expect(find.text('idle model'), findsOneWidget);
    expect(feed.copyFrame(), everyElement(0));
    expect(feed.preview, isNull);
    feed.button(0, 1);
    feed.button(2, 1);
    await tester.pump(const Duration(seconds: 1));
    expect(feed.preview, isNull);
    expect(find.byType(OutlinedButton), findsNothing);
  });
}
