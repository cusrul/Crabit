import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_inappwebview/flutter_inappwebview.dart';

import 'workshop_opencode_navigation.dart';

/// InAppWebView host for the official OpenCode pane on phones.
///
/// Security posture mirrors the Windows WebView2 host as far as the Android
/// WebView allows:
/// - private browsing data for this pane only;
/// - top-level navigations limited to the one configured backend origin;
/// - popups, file access, geolocation and third-party cookies disabled;
/// - HTTP Basic and invalid server-certificate challenges declined;
/// - no downloads or JavaScript window.open;
/// - a main-frame load error is reported through [onLoadFailure].
class WorkshopOpenCodeWebView extends StatefulWidget {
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
  State<WorkshopOpenCodeWebView> createState() =>
      _WorkshopOpenCodeWebViewState();
}

class _WorkshopOpenCodeWebViewState extends State<WorkshopOpenCodeWebView> {
  InAppWebViewController? _controller;
  String? _error;
  bool _loading = true;
  bool _disposed = false;
  int _generation = 0;

  @override
  void didUpdateWidget(covariant WorkshopOpenCodeWebView oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.url != widget.url ||
        oldWidget.originPolicy != widget.originPolicy) {
      if (mounted) {
        setState(() {
          _generation++;
          _error = null;
          _loading = true;
        });
      }
    }
  }

  @override
  void dispose() {
    _disposed = true;
    final controller = _controller;
    _controller = null;
    controller?.dispose();
    super.dispose();
  }

  void _reportLoadFailure(WorkshopOpenCodeLoadFailure failure) {
    if (_disposed) return;
    if (mounted) setState(() => _loading = false);
    try {
      widget.onLoadFailure?.call(failure);
    } catch (_) {
      // A host callback must not break native WebView event dispatch.
    }
  }

  bool _allows(WebUri? uri) {
    if (uri == null) return false;
    final parsed = Uri.tryParse(uri.toString());
    return widget.originPolicy.allows(parsed);
  }

  void _block(WebUri? uri) {
    final parsed = uri == null ? null : Uri.tryParse(uri.toString());
    // Internal schemes (about:, data:, chrome-error:) are not remote
    // navigations and must not be reported as blocked origins.
    if (parsed != null &&
        (parsed.scheme == 'http' || parsed.scheme == 'https')) {
      try {
        widget.onBlockedNavigation?.call(parsed);
      } catch (_) {
        // Never let a diagnostic callback break navigation handling.
      }
    }
    final controller = _controller;
    if (controller != null) {
      unawaited(controller.stopLoading().catchError((Object _) {}));
    }
    if (mounted) setState(() => _loading = false);
  }

  Map<String, String> get _headers =>
      widget.url.path.startsWith('/auth/connect/')
          ? const {
              'Accept': 'text/html,application/xhtml+xml;q=0.9,*/*;q=0.8',
            }
          : const {};

  @override
  Widget build(BuildContext context) {
    final error = _error;
    if (error != null) {
      return _WorkshopOpenCodeMobileErrorView(
        message: error,
        onRetry: () => setState(() {
          _generation++;
          _error = null;
          _loading = true;
        }),
      );
    }

    return Stack(
      fit: StackFit.expand,
      children: [
        ColoredBox(
          color:
              widget.backgroundColor ?? Theme.of(context).colorScheme.surface,
          child: InAppWebView(
            key: ValueKey<int>(_generation),
            initialUrlRequest: URLRequest(
              url: WebUri(widget.url.toString()),
              headers: _headers,
            ),
            initialSettings: InAppWebViewSettings(
              useShouldOverrideUrlLoading: true,
              javaScriptEnabled: true,
              javaScriptCanOpenWindowsAutomatically: false,
              supportMultipleWindows: false,
              incognito: true,
              cacheEnabled: false,
              thirdPartyCookiesEnabled: false,
              allowFileAccess: false,
              allowContentAccess: false,
              geolocationEnabled: false,
              mediaPlaybackRequiresUserGesture: true,
              disableContextMenu: true,
            ),
            onWebViewCreated: (controller) {
              if (!_disposed) _controller = controller;
            },
            shouldOverrideUrlLoading: (controller, action) async {
              final allowed = _allows(action.request.url);
              if (!allowed) _block(action.request.url);
              return allowed
                  ? NavigationActionPolicy.ALLOW
                  : NavigationActionPolicy.CANCEL;
            },
            onUpdateVisitedHistory: (controller, url, isReload) {
              if (url == null || _allows(url)) return;
              final parsed = Uri.tryParse(url.toString());
              if (parsed == null ||
                  (parsed.scheme != 'http' && parsed.scheme != 'https')) {
                return;
              }
              _block(url);
            },
            onReceivedHttpAuthRequest: (controller, challenge) async =>
                HttpAuthResponse(action: HttpAuthResponseAction.CANCEL),
            onReceivedServerTrustAuthRequest: (controller, challenge) async {
              _reportLoadFailure(
                const WorkshopOpenCodeLoadFailure(
                  errorCode: -1,
                  description: 'TLS certificate rejected for the backend.',
                ),
              );
              return ServerTrustAuthResponse(
                action: ServerTrustAuthResponseAction.CANCEL,
              );
            },
            onReceivedError: (controller, request, error) {
              if (request.isForMainFrame ?? true) {
                _reportLoadFailure(
                  WorkshopOpenCodeLoadFailure(
                    errorCode: -1,
                    description: error.description,
                  ),
                );
              }
            },
            onLoadStart: (controller, url) {
              if (mounted && !_disposed) setState(() => _loading = true);
            },
            onLoadStop: (controller, url) {
              if (mounted && !_disposed) setState(() => _loading = false);
            },
            onCreateWindow: (controller, action) async => false,
            onDownloadStartRequest: (controller, request) {},
          ),
        ),
        if (_loading)
          const Align(
            alignment: Alignment.topCenter,
            child: LinearProgressIndicator(minHeight: 2),
          ),
      ],
    );
  }
}

class _WorkshopOpenCodeMobileErrorView extends StatelessWidget {
  const _WorkshopOpenCodeMobileErrorView({
    required this.message,
    required this.onRetry,
  });

  final String message;
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    return Material(
      color: Theme.of(context).colorScheme.surface,
      child: Center(
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 520),
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(
                  Icons.web_asset_off_outlined,
                  size: 40,
                  color: Theme.of(context).colorScheme.error,
                ),
                const SizedBox(height: 12),
                Text(message, textAlign: TextAlign.center),
                const SizedBox(height: 16),
                FilledButton.tonal(
                  onPressed: onRetry,
                  child: const Text('重试'),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
