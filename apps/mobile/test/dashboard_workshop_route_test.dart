import 'package:crabit_watch_app/core/device/device_center_controller.dart';
import 'package:crabit_watch_app/core/theme/app_theme.dart';
import 'package:crabit_watch_app/presentation/pages/home/dashboard_page.dart';
import 'package:crabit_watch_app/presentation/widgets/watch_preview_stage.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/fake_device_link.dart';
import 'support/watch_preview_stub.dart';

void main() {
  testWidgets('dashboard keeps its own actions instead of hosting the workshop',
      (tester) async {
    tester.view.physicalSize = const Size(1000, 760);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final link = FakeDeviceLink();
    final controller = DeviceCenterController(link: link);
    addTearDown(controller.dispose);

    await tester.pumpWidget(
      MaterialApp(
        theme: AppTheme.lightTheme,
        home: DashboardPage(
            controller: controller, previewBuilder: buildPreviewStub),
      ),
    );

    // The device dashboard stays the default route.
    expect(find.text('设备'), findsOneWidget);
    expect(find.text('Crabit-Watch'), findsOneWidget);
    // The workshop is a navigation destination now, not an app-bar action that
    // looked like a debug switch.
    expect(find.text('App 工坊'), findsNothing);
    expect(find.text('① 预览当前 App'), findsNothing);
    // The home stage is already the 3D model, so it rotates in place instead
    // of opening a second model page.
    final stage = tester.widget<WatchPreviewStage>(find.byType(WatchPreviewStage));
    expect(find.textContaining('拖动旋转'),
        stage.interactive ? findsOneWidget : findsNothing);

    await tester.tap(find.byTooltip('更多'));
    await tester.pumpAndSettle();
    expect(find.text('查看模型'), findsNothing);
    expect(find.text('链路诊断'), findsOneWidget);
    // Neither a phone preview picker nor a LAN host belongs to the dashboard.
    expect(find.text('预览来源'), findsNothing);
    expect(find.text('手机查看'), findsNothing);
    expect(link.connectCalls, 0);
  });
}
