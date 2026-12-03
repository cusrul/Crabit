// Opt-in layout screenshots at phone sizes. Run with:
//   CRABIT_UI_REVIEW=path flutter test test/ui_review_screens_test.dart
import 'dart:async';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:crabit_watch_app/core/device/device_center_controller.dart';
import 'package:crabit_watch_app/core/settings/preferences_gateway.dart';
import 'package:crabit_watch_app/core/settings/preferences_protocol.dart';
import 'package:crabit_watch_app/core/settings/settings_gateway.dart';
import 'package:crabit_watch_app/core/settings/settings_protocol.dart';
import 'package:crabit_watch_app/core/theme/app_theme.dart';
import 'package:crabit_watch_app/presentation/pages/home/dashboard_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_page.dart';
import 'package:crabit_watch_app/presentation/pages/home/local_sdk_workshop_runtime.dart';
import 'package:crabit_watch_app/presentation/pages/settings/settings_page.dart';
import 'package:crabit_watch_app/presentation/pages/tools/tools_page.dart';
import 'package:crabit_watch_app/presentation/widgets/app_shell.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'support/fake_device_link.dart';
import 'support/watch_preview_stub.dart';

class _Preview extends Fake implements WorkshopPreview {
  final _frames = StreamController<Uint8List>.broadcast();
  bool closed = false;

  @override
  Stream<Uint8List> get frames => _frames.stream;

  @override
  String get diagnostics => '';

  void render() {
    final frame = Uint8List(1024);
    // A recognisable pattern so the OLED surface is not a plain black box.
    for (var i = 0; i < frame.length; i += 2) {
      frame[i] = 0x55;
    }
    _frames.add(frame);
  }

  @override
  void send(String event) {}

  @override
  Future<void> simulate(String event) async {}

  @override
  Future<void> close() async {
    closed = true;
    unawaited(_frames.close());
  }
}

class _Runtime extends Fake implements LocalSdkWorkshopRuntime {
  final livePreview = _Preview();

  @override
  Future<void> initialize() async {}

  @override
  Future<List<WorkshopSavedBuild>> listBuilds() async => const [];

  @override
  Future<WorkshopVersion> freeze(WorkshopAuthor? author) async =>
      WorkshopVersion(Directory('stage'), '/stage', 'a' * 64);

  @override
  Future<WorkshopPreview> preview(WorkshopVersion version) async => livePreview;

  @override
  Future<void> build(WorkshopVersion version) async {}

  @override
  Future<void> publishTrial(WorkshopVersion version) async {}

  @override
  Future<void> releaseVersion(WorkshopVersion version) async {}
}

class _SettingsGateway extends ChangeNotifier implements SettingsGateway {
  @override
  Stream<SettingsReply> get watchChanges => const Stream<SettingsReply>.empty();
  @override
  bool ready = true;
  @override
  Future<SettingsReply> read() async => SettingsReply(
      'snapshot',
      'none',
      'unchanged',
      const WatchSettings(
          brightness: 500,
          invert: false,
          screenOffMs: 3000,
          deepSleepMs: 10000));
  @override
  Future<SettingsReply> apply(Map<String, int> patch) async => read();
}

class _Remembered extends ChangeNotifier
    implements RememberedConnectionPreference {
  @override
  bool enabled = false;
  @override
  bool saving = false;
  @override
  String status = '连接偏好已关闭';
  @override
  bool hasRememberedDevice = false;
  @override
  Future<void> setEnabled(bool value) async {}
}

class _Preferences extends ChangeNotifier implements PreferencesGateway {
  @override
  Stream<PreferencesReply> get watchChanges => const Stream<PreferencesReply>.empty();
  @override
  bool ready = true;
  @override
  Future<PreferencesReply> read() async => PreferencesReply(
      'snapshot',
      'none',
      const WatchPreferences(
          pat: false,
          qmi: true,
          lift: false,
          tap: true,
          sound: true,
          led: false,
          volume: 25,
          ledLevel: 70,
          face: 1,
          deepSleep: true));
  @override
  Future<PreferencesReply> apply(Map<String, int> patch) async => read();
}

Widget _settingsPage() => SettingsPage(
    gateway: _SettingsGateway(),
    rememberedConnection: _Remembered(),
    preferencesGateway: _Preferences());

class _StubPage extends StatelessWidget {
  const _StubPage(this.label);
  final String label;

  @override
  Widget build(BuildContext context) =>
      Scaffold(body: Center(child: Text(label)));
}

void main() {
  final output = Platform.environment['CRABIT_UI_REVIEW'];
  testWidgets('phone layout screenshots', (tester) async {
    await tester.runAsync(() async {
      for (final family in ['ProductPreview', 'Roboto']) {
        await (FontLoader(family)
              ..addFont(File('C:/Windows/Fonts/simhei.ttf')
                  .readAsBytes()
                  .then(ByteData.sublistView)))
            .load();
      }
      await (FontLoader('MaterialIcons')
            ..addFont(
                File('build/unit_test_assets/fonts/MaterialIcons-Regular.otf')
                    .readAsBytes()
                    .then(ByteData.sublistView)))
          .load();
    });
    final directory = Directory(output!)..createSync(recursive: true);
    final boundary = GlobalKey();
    final theme = AppTheme.lightTheme.copyWith(
        textTheme:
            AppTheme.lightTheme.textTheme.apply(fontFamily: 'ProductPreview'));

    Future<void> show(Widget child, Size size) async {
      tester.view.physicalSize = size;
      tester.view.devicePixelRatio = 1;
      await tester.pumpWidget(MaterialApp(
        theme: theme,
        home: RepaintBoundary(key: boundary, child: child),
      ));
      await tester.pump();
    }

    Future<void> capture(String name) async {
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      final render =
          boundary.currentContext!.findRenderObject()! as RenderRepaintBoundary;
      await tester.runAsync(() async {
        final image = await render.toImage();
        final bytes = await image.toByteData(format: ui.ImageByteFormat.png);
        await File('${directory.path}/$name.png')
            .writeAsBytes(bytes!.buffer.asUint8List());
        image.dispose();
      });
    }

    final link = FakeDeviceLink();
    final controller = DeviceCenterController(link: link);
    addTearDown(controller.dispose);
    final runtime = _Runtime();
    addTearDown(runtime.livePreview.close);

    Widget shell() => AppShell(pages: [
          DashboardPage(
              controller: controller, previewBuilder: buildPreviewStub),
          LocalSdkWorkshopPage(
              runtime: runtime,
              modelBuilder: (context, feed) => const ColoredBox(
                  color: Color(0xFF1A1A1A),
                  child: Center(child: Text('3D 占位')))),
          const _StubPage('工具'),
          _settingsPage(),
        ]);

    // Phone-size navigation with all six destinations.
    await show(shell(), const Size(360, 640));
    await capture('phone-360-shell');

    await show(shell(), const Size(320, 640));
    await capture('phone-320-shell');

    // The workshop page itself at phone width.
    Widget workshop({Key? key, LocalSdkWorkshopRuntime? useRuntime}) =>
        LocalSdkWorkshopPage(
            key: key,
            runtime: useRuntime ?? runtime,
            a7DeploymentSupported: false,
            modelBuilder: (context, feed) => const ColoredBox(
                color: Color(0xFF1A1A1A), child: Center(child: Text('3D 占位'))));
    await show(workshop(), const Size(360, 640));
    await capture('phone-360-workshop-empty');

    // Same page after a (fake) freeze + live preview.
    await tester.scrollUntilVisible(find.text('① 预览当前 App'), 250,
        scrollable: find.byType(Scrollable).last);
    await tester.tap(find.text('① 预览当前 App'));
    await tester.pump();
    runtime.livePreview.render();
    await tester.pumpAndSettle();
    await tester.drag(find.byType(Scrollable).last, const Offset(0, 400));
    await tester.pumpAndSettle();
    await capture('phone-360-workshop-live');

    await tester.tap(find.text('创作'));
    await tester.pumpAndSettle();
    await capture('phone-360-workshop-author');

    await show(_settingsPage(), const Size(360, 640));
    await capture('phone-360-settings');

    await show(const ToolsPage(), const Size(360, 640));
    await capture('phone-360-tools');

    await show(workshop(), const Size(320, 640));
    await capture('phone-320-workshop-empty');

    await show(
        const LocalSdkWorkshopPage(
            key: ValueKey('connect-form'), backendRequired: true),
        const Size(360, 640));
    await capture('phone-360-workshop-connect');

    // Pixel 5 logical size with real system insets (status bar 24, gesture 34).
    void insets(double top, double bottom) {
      tester.view.padding = FakeViewPadding(top: top, bottom: bottom);
      tester.view.viewPadding = FakeViewPadding(top: top, bottom: bottom);
    }

    insets(24, 34);
    await show(shell(), const Size(393, 851));
    await capture('pixel5-shell');

    // The readouts sit below the fold; capture them on their own.
    await tester.drag(
        find.byKey(const ValueKey('device-scroll')), const Offset(0, -620));
    await tester.pumpAndSettle();
    await capture('pixel5-shell-readings');

    await show(
        LocalSdkWorkshopPage(
            key: const ValueKey('pixel5-workshop'), backendRequired: true),
        const Size(393, 851));
    await capture('pixel5-workshop-connect');

    await show(workshop(), const Size(393, 851));
    await capture('pixel5-workshop-preview');

    // Live preview at phone size: the touch pad replaces the 7-button row.
    final phoneRuntime = _Runtime();
    addTearDown(phoneRuntime.livePreview.close);
    await show(
        workshop(key: const ValueKey('pixel5-live'), useRuntime: phoneRuntime),
        const Size(393, 851));
    await tester.scrollUntilVisible(find.text('① 预览当前 App'), 250,
        scrollable: find.byType(Scrollable).last);
    await tester.tap(find.text('① 预览当前 App'));
    await tester.pump();
    phoneRuntime.livePreview.render();
    await tester.pumpAndSettle();
    await tester.drag(find.byType(Scrollable).last, const Offset(0, 600));
    await tester.pumpAndSettle();
    await capture('pixel5-workshop-live');
    insets(0, 0);

    // Phone in landscape: wide but short, so the workshop stays one pane.
    await show(shell(), const Size(851, 393));
    await capture('phone-landscape-shell');

    await show(workshop(key: const ValueKey('landscape-workshop')),
        const Size(851, 393));
    await capture('phone-landscape-workshop');

    await show(workshop(), const Size(1280, 800));
    await capture('desktop-1280-workshop-empty');

    final desktopRuntime = _Runtime();
    addTearDown(desktopRuntime.livePreview.close);
    await show(
        workshop(
            key: const ValueKey('desktop-live'), useRuntime: desktopRuntime),
        const Size(1280, 800));
    await tester.tap(find.text('① 预览当前 App'));
    await tester.pump();
    desktopRuntime.livePreview.render();
    await tester.pumpAndSettle();
    await capture('desktop-1280-workshop-live');

    tester.view.resetPhysicalSize();
    tester.view.resetDevicePixelRatio();
    await tester.pumpWidget(const SizedBox.shrink());
  }, skip: output == null);
}
