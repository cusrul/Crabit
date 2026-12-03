import 'package:flutter/material.dart';

import 'workshop_opencode_navigation.dart';

/// Non-IO fallback for platforms where the Windows WebView2 host is not
/// available (currently the web build).
///
/// This file is selected by the conditional import in
/// `workshop_opencode_pane.dart`; it must not import `dart:io` or the Windows
/// plugin.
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

  @override
  Widget build(BuildContext context) {
    return ColoredBox(
      color: backgroundColor ?? Theme.of(context).colorScheme.surface,
      child: const Center(
        child: Padding(
          padding: EdgeInsets.all(24),
          child: Text('官方 OpenCode 面板仅支持 Windows。'),
        ),
      ),
    );
  }
}
