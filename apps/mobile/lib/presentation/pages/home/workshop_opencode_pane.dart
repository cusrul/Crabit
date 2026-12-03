import 'package:flutter/material.dart';

import 'workshop_opencode_navigation.dart';
import 'workshop_opencode_webview_stub.dart'
    if (dart.library.io) 'workshop_opencode_webview_native.dart';

/// Optional test seam. Production callers should leave this null.
typedef WorkshopOpenCodeDebugWebViewBuilder = Widget Function(
  BuildContext context,
  Uri url,
  WorkshopOpenCodeOriginPolicy policy,
  void Function(Uri blockedUrl) onBlocked,
);

/// Embedded official OpenCode page, restricted to one exact origin.
///
/// The [url] is normally the official pairing URL printed by the OpenCode
/// server; its query (for example a pairing token) is preserved and loaded
/// unchanged. On Windows this is a loopback origin. A phone accepting the LAN
/// authoring opt-in passes the same backend host and the OpenCode pane port.
///
/// Top-level navigation is restricted to the pairing origin; popups and
/// HTTP Basic challenges are declined.
///
/// Windows keeps WebView2 and the loopback-only policy. Android uses
/// flutter_inappwebview and must pass the one configured backend origin in
/// [backendOrigin]; without it the loopback-only policy applies.
class WorkshopOpenCodePane extends StatefulWidget {
  const WorkshopOpenCodePane({
    super.key,
    required this.url,
    this.backendOrigin,
    this.backgroundColor,
    this.onNavigationBlocked,
    this.onLoadFailure,
    @visibleForTesting this.debugWebViewBuilder,
  });

  /// Official OpenCode pairing URL, including any pairing query.
  final Uri url;

  /// The exact LAN backend origin the user configured on the phone form.
  /// Null keeps the Windows loopback-only policy.
  final Uri? backendOrigin;

  /// WebView background while the page loads.
  final Color? backgroundColor;

  /// Called when a top-level navigation or redirect leaves the exact origin.
  /// The URL is app-internal; do not log it if it may contain a pairing token.
  final ValueChanged<Uri>? onNavigationBlocked;

  /// Called when the top-level document fails to load.
  final ValueChanged<WorkshopOpenCodeLoadFailure>? onLoadFailure;

  /// Test-only replacement for the native WebView2 host.
  final WorkshopOpenCodeDebugWebViewBuilder? debugWebViewBuilder;

  @override
  State<WorkshopOpenCodePane> createState() => _WorkshopOpenCodePaneState();
}

class _WorkshopOpenCodePaneState extends State<WorkshopOpenCodePane> {
  WorkshopOpenCodeOriginPolicy? _policy;
  String? _inputError;
  String? _blockedOrigin;
  int _instance = 0;

  @override
  void initState() {
    super.initState();
    _refreshInput();
  }

  @override
  void didUpdateWidget(covariant WorkshopOpenCodePane oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.url != widget.url ||
        oldWidget.backendOrigin != widget.backendOrigin) {
      _instance++;
      _blockedOrigin = null;
      _refreshInput();
    }
  }

  void _refreshInput() {
    final backend = widget.backendOrigin;
    _policy = backend == null
        ? WorkshopOpenCodeOriginPolicy.tryCreate(widget.url)
        : WorkshopOpenCodeOriginPolicy.tryCreateForBackend(
            widget.url,
            backend,
          );
    if (_policy == null) {
      _inputError = backend == null
          ? '只允许加载本机 loopback 的 OpenCode 页面。'
              '请使用 http(s)://127.0.0.1、localhost 或 [::1] 的官方配对地址。'
          : '只允许加载已配置后端 origin 的 OpenCode 页面。'
              '请检查后端地址与配对地址是否一致。';
      return;
    }
    _inputError = null;
  }

  void _handleBlocked(Uri blockedUrl) {
    final String safeOrigin = workshopOpenCodeSafeOriginLabel(blockedUrl);
    if (mounted) {
      setState(() => _blockedOrigin = safeOrigin);
    }
    widget.onNavigationBlocked?.call(
      workshopOpenCodeSafeOriginUri(blockedUrl),
    );
  }

  @override
  Widget build(BuildContext context) {
    final WorkshopOpenCodeOriginPolicy? policy = _policy;
    final String? inputError = _inputError;
    if (policy == null || inputError != null) {
      return _WorkshopOpenCodeInvalidView(
        message: inputError ?? '无法验证 OpenCode 地址。',
        originLabel: workshopOpenCodeSafeOriginLabel(widget.url),
      );
    }

    final WorkshopOpenCodeDebugWebViewBuilder? debugBuilder =
        widget.debugWebViewBuilder;
    final Widget webView = debugBuilder != null
        ? debugBuilder(context, widget.url, policy, _handleBlocked)
        : WorkshopOpenCodeWebView(
            key: ValueKey<int>(_instance),
            url: widget.url,
            originPolicy: policy,
            backgroundColor: widget.backgroundColor,
            onBlockedNavigation: _handleBlocked,
            onLoadFailure: widget.onLoadFailure,
          );

    return Column(
      children: [
        if (_blockedOrigin != null)
          _WorkshopOpenCodeBlockedBanner(
            originLabel: _blockedOrigin!,
            onDismiss: () {
              if (mounted) {
                setState(() => _blockedOrigin = null);
              }
            },
          ),
        Expanded(child: webView),
      ],
    );
  }
}

class _WorkshopOpenCodeBlockedBanner extends StatelessWidget {
  const _WorkshopOpenCodeBlockedBanner({
    required this.originLabel,
    required this.onDismiss,
  });

  final String originLabel;
  final VoidCallback onDismiss;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    return Material(
      color: colors.errorContainer,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(12, 6, 4, 6),
        child: Row(
          children: [
            Icon(Icons.shield_outlined,
                size: 18, color: colors.onErrorContainer),
            const SizedBox(width: 8),
            Expanded(
              child: Text(
                '已阻止跳转到 $originLabel。仅允许当前 OpenCode origin。',
                style: TextStyle(color: colors.onErrorContainer),
              ),
            ),
            IconButton(
              onPressed: onDismiss,
              icon: const Icon(Icons.close, size: 18),
              color: colors.onErrorContainer,
              tooltip: '关闭',
            ),
          ],
        ),
      ),
    );
  }
}

class _WorkshopOpenCodeInvalidView extends StatelessWidget {
  const _WorkshopOpenCodeInvalidView({
    required this.message,
    required this.originLabel,
  });

  final String message;
  final String originLabel;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    return Material(
      color: colors.surface,
      child: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 560),
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(Icons.link_off, size: 40, color: colors.error),
                const SizedBox(height: 12),
                Text(message, textAlign: TextAlign.center),
                const SizedBox(height: 8),
                Text(
                  '当前地址来源：$originLabel',
                  textAlign: TextAlign.center,
                  style: TextStyle(color: colors.onSurfaceVariant),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
