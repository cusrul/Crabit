import 'package:crabit_watch_app/core/update/app_update_models.dart';
import 'package:crabit_watch_app/core/update/app_update_service.dart';
import 'package:crabit_watch_app/presentation/pages/settings/app_update_page.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

const _sha = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';

class _FakeController implements AppUpdateController {
  _FakeController({
    this.checkResult = const AppUpdateCheck(
      status: AppUpdateStatus.upToDate,
      message: '已是最新版本 1.0.0。',
    ),
    this.permission = false,
  });

  final AppUpdateCheck checkResult;
  final bool permission;
  int installs = 0;
  int checks = 0;
  bool openedSettings = false;

  @override
  Future<AppVersion> currentVersion() async =>
      const AppVersion(code: 1, name: '1.0.0');

  @override
  Future<AppUpdateCheck> check() async {
    checks++;
    return checkResult;
  }

  @override
  Future<void> downloadAndInstall(
    AppRelease release, {
    void Function(int received, int total)? onProgress,
  }) async {
    installs++;
    onProgress?.call(5, 10);
    if (permission) {
      throw const AppUpdatePermissionException('请先允许安装未知应用。');
    }
  }

  @override
  Future<void> openInstallSettings() async {
    openedSettings = true;
  }
}

AppRelease _release() => AppRelease(
      versionCode: 2,
      versionName: '1.1.0',
      notes: '修复远程工坊连接',
      artifact: AppArtifact(
        url: Uri.parse('https://example.com/crabit.apk'),
        sha256: _sha,
        kind: 'apk',
        size: 10,
      ),
    );

void main() {
  testWidgets('shows the current version and installs an available update',
      (tester) async {
    final controller = _FakeController(
      checkResult: AppUpdateCheck(
        status: AppUpdateStatus.available,
        release: _release(),
      ),
    );
    await tester.pumpWidget(
      MaterialApp(home: AppUpdatePage(controller: controller)),
    );
    await tester.pumpAndSettle();

    expect(find.text('1.0.0 (1)'), findsOneWidget);

    await tester.tap(find.byKey(const Key('app-update-check')));
    await tester.pumpAndSettle();
    expect(controller.checks, 1);
    expect(find.textContaining('发现新版本 1.1.0'), findsOneWidget);
    expect(find.text('修复远程工坊连接'), findsOneWidget);

    final install = find.byKey(const Key('app-update-install'));
    await tester.ensureVisible(install);
    await tester.tap(install);
    await tester.pumpAndSettle();

    expect(controller.installs, 1);
    expect(find.textContaining('更新已开始'), findsOneWidget);
  });

  testWidgets('a missing install permission offers the settings button',
      (tester) async {
    final controller = _FakeController(
      permission: true,
      checkResult: AppUpdateCheck(
        status: AppUpdateStatus.available,
        release: _release(),
      ),
    );
    await tester.pumpWidget(
      MaterialApp(home: AppUpdatePage(controller: controller)),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('app-update-check')));
    await tester.pumpAndSettle();
    final install = find.byKey(const Key('app-update-install'));
    await tester.ensureVisible(install);
    await tester.tap(install);
    await tester.pumpAndSettle();

    expect(find.textContaining('请先允许安装未知应用'), findsOneWidget);
    final settings = find.byKey(const Key('app-update-permission'));
    await tester.ensureVisible(settings);
    await tester.tap(settings);
    await tester.pumpAndSettle();
    expect(controller.openedSettings, isTrue);
  });

  testWidgets('an up-to-date check still allows checking again',
      (tester) async {
    final controller = _FakeController();
    await tester.pumpWidget(
      MaterialApp(home: AppUpdatePage(controller: controller)),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('app-update-check')));
    await tester.pumpAndSettle();

    expect(find.textContaining('已是最新版本'), findsOneWidget);
    expect(find.byKey(const Key('app-update-check')), findsOneWidget);
  });
}
