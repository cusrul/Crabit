import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import 'workshop_opencode_navigation.dart';
import 'workshop_opencode_webview_mobile.dart' as mobile;
import 'workshop_opencode_webview_windows.dart' as windows;

/// Picks the native OpenCode host for the current IO platform.
///
/// Dart conditional imports can distinguish the web from IO but not Windows
/// from Android, so this thin dispatcher keeps both plugin implementations in
/// the IO build. Windows continues to use the WebView2 (webview_windows) host;
/// Android uses flutter_inappwebview. No Flutter widget tree offers a
/// compile-time `dart.library.` constant for a specific operating system.
class WorkshopOpenCodeWebView extends StatelessWidget {
  const WorkshopOpenCodeWebView({
    super.key,
    required this.url,
    required this.originPolicy,
    this.backgroundColor,
    this.onBlockedNavigation,
    this.onLoadFailure,
  });

  final Uri url;
  final WorkshopOpenCodeOriginPolicy originPolicy;
  final Color? backgroundColor;
  final void Function(Uri blockedUrl)? onBlockedNavigation;
  final void Function(WorkshopOpenCodeLoadFailure failure)? onLoadFailure;

  bool get _useWindowsView =>
      !kIsWeb && defaultTargetPlatform == TargetPlatform.windows;

  @override
  Widget build(BuildContext context) {
    if (_useWindowsView) {
      return windows.WorkshopOpenCodeWebView(
        url: url,
        originPolicy: originPolicy,
        backgroundColor: backgroundColor,
        onBlockedNavigation: onBlockedNavigation,
        onLoadFailure: onLoadFailure,
      );
    }
    if (!kIsWeb &&
        (defaultTargetPlatform == TargetPlatform.android ||
            defaultTargetPlatform == TargetPlatform.iOS)) {
      return mobile.WorkshopOpenCodeWebView(
        url: url,
        originPolicy: originPolicy,
        backgroundColor: backgroundColor,
        onBlockedNavigation: onBlockedNavigation,
        onLoadFailure: onLoadFailure,
      );
    }
    return ColoredBox(
      color: backgroundColor ?? Theme.of(context).colorScheme.surface,
      child: const Center(
        child: Padding(
          padding: EdgeInsets.all(24),
          child: Text('官方 OpenCode 面板只支持 Windows 和 Android。'),
        ),
      ),
    );
  }
}
