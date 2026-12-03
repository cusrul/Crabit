import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart' show PlatformException;
import 'package:url_launcher/url_launcher.dart';
import 'package:webview_all_windows/webview_all_windows.dart';
import 'package:webview_platform_interface/webview_platform_interface.dart';

import 'workshop_opencode_navigation.dart';

/// WebView2 host for the official OpenCode pane.
///
/// Security posture:
/// - top-level navigations are limited to the exact initial loopback origin;
/// - native WebView2 rules also block off-origin document requests in frames;
/// - each controller uses a separate private browser store for its auth cookie;
/// - popup targets follow the same routing as top-level links;
/// - downloads and user-facing DevTools are disabled;
/// - every permission request is denied;
/// - invalid TLS certificates are rejected;
/// - HTTP Basic challenges are declined; the browser uses official pairing.
///
/// The selected plugin owns Win32 keyboard focus and IME forwarding, so no
/// hidden text field or key-event bridge is used here.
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
  WindowsWebViewController? _controller;
  String? _error;
  bool _loading = true;
  bool _disposed = false;
  int _generation = 0;

  Future<void> _openExternal(Uri uri, int generation) async {
    try {
      if (await launchUrl(uri, mode: LaunchMode.externalApplication)) {
        return;
      }
    } catch (_) {}
    if (mounted && !_disposed && generation == _generation) {
      ScaffoldMessenger.maybeOf(context)?.showSnackBar(
        const SnackBar(content: Text('无法打开系统浏览器。')),
      );
    }
  }

  @override
  void initState() {
    super.initState();
    unawaited(_start());
  }

  @override
  void didUpdateWidget(covariant WorkshopOpenCodeWebView oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.url != widget.url ||
        oldWidget.originPolicy != widget.originPolicy) {
      unawaited(_restart());
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _generation++;
    final WindowsWebViewController? controller = _controller;
    _controller = null;
    if (controller != null) {
      unawaited(controller.dispose().catchError((Object _) {}));
    }
    super.dispose();
  }

  Future<void> _restart() async {
    final WindowsWebViewController? old = _controller;
    _controller = null;
    final int generation = ++_generation;
    if (mounted) {
      setState(() {
        _error = null;
        _loading = true;
      });
    }
    if (old != null) {
      try {
        await old.dispose();
      } catch (_) {
        // The new session still gets a chance to start.
      }
    }
    if (_disposed || generation != _generation) {
      return;
    }
    await _start(generation: generation);
  }

  Future<void> _start({int? generation}) async {
    final int run = generation ?? ++_generation;
    if (_disposed) {
      return;
    }
    if (kIsWeb || defaultTargetPlatform != TargetPlatform.windows) {
      _setError('官方 OpenCode 面板仅支持 Windows。');
      return;
    }

    WindowsWebViewController? controller;
    bool adopted = false;
    try {
      controller = WindowsWebViewController(
        const WindowsWebViewControllerCreationParams(
          // Cookies are scoped to hosts, not to ports. Two authenticated
          // workshop servers on 127.0.0.1 must not share a cookie jar.
          sessionMode: WebViewSessionMode.isolatedIncognito,
          popupWindowPolicy: WindowsPopupWindowPolicy.sameWindow,
          devToolsEnabled: false,
          browserAcceleratorKeysEnabled: false,
          downloadsEnabled: false,
        ),
      );
      final WindowsWebViewController sessionController = controller;
      final WindowsNavigationDelegate delegate = WindowsNavigationDelegate(
        const WindowsNavigationDelegateCreationParams(),
      );

      await delegate.setOnNavigationRequest((request) {
        if (_disposed || run != _generation) {
          return NavigationDecision.prevent;
        }
        final WorkshopOpenCodeNavigationDecision decision =
            decideWorkshopOpenCodeNavigation(
          widget.originPolicy,
          request.url,
          onBlocked: widget.onBlockedNavigation,
          onExternal: (uri) => unawaited(_openExternal(uri, run)),
        );
        return decision == WorkshopOpenCodeNavigationDecision.allow
            ? NavigationDecision.navigate
            : NavigationDecision.prevent;
      });

      await delegate.setOnHttpAuthRequest((request) => request.onCancel());

      await delegate.setOnSSlAuthError((error) {
        unawaited(error.cancel());
        _reportLoadFailure(
          const WorkshopOpenCodeLoadFailure(
            errorCode: -1,
            description: 'TLS certificate rejected for the loopback endpoint.',
          ),
        );
      });

      await delegate.setOnWebResourceError((error) {
        if (error.isForMainFrame ?? true) {
          _reportLoadFailure(
            WorkshopOpenCodeLoadFailure(
              errorCode: error.errorCode,
              description: error.description,
            ),
          );
        }
      });

      await delegate.setOnPageStarted((_) {
        if (mounted && !_disposed) {
          setState(() => _loading = true);
        }
      });

      await delegate.setOnPageFinished((_) {
        if (mounted && !_disposed) {
          setState(() => _loading = false);
        }
      });

      await delegate.setOnUrlChange((change) {
        final String? rawUrl = change.url;
        if (rawUrl == null) {
          return;
        }
        final Uri? uri = Uri.tryParse(rawUrl);
        if (uri == null || (uri.scheme != 'http' && uri.scheme != 'https')) {
          // WebView2 uses internal schemes (about:, data:, chrome-error:)
          // during startup and error rendering. Those are not top-level
          // remote navigations and must not stop a valid local load.
          return;
        }
        if (widget.originPolicy.allows(uri)) {
          return;
        }
        widget.onBlockedNavigation?.call(uri);
        if (mounted && !_disposed) {
          setState(() => _loading = false);
        }
        unawaited(sessionController.stopLoading().catchError((Object _) {}));
      });

      await sessionController.setPlatformNavigationDelegate(delegate);
      // NavigationStarting is top-level only. The native document rules apply
      // to both frames and the main page; later matching rules win.
      final origin = widget.originPolicy;
      final protected = await sessionController.configureContentRules([
        {
          'urlPattern': '*',
          'resourceTypes': ['document'],
          'action': 'block',
        },
        {
          'urlPattern': '${origin.originLabel}/*',
          'resourceTypes': ['document'],
          'action': 'allow',
        },
        if ((origin.scheme == 'http' && origin.port == 80) ||
            (origin.scheme == 'https' && origin.port == 443))
          {
            'urlPattern':
                '${Uri(scheme: origin.scheme, host: origin.host).origin}/*',
            'resourceTypes': ['document'],
            'action': 'allow',
          },
      ]);
      if (!protected) {
        throw StateError('Unable to restrict WebView2 document requests.');
      }
      await sessionController.setJavaScriptMode(JavaScriptMode.unrestricted);
      await sessionController.setContextMenuEnabled(false);
      await sessionController.setOnPlatformPermissionRequest((request) {
        unawaited(request.deny());
      });
      await sessionController.setBackgroundColor(
        widget.backgroundColor ?? const Color(0xFF1E1E1E),
      );

      final Map<String, String> headers = <String, String>{};
      // OpenCode returns a session token as JSON to API clients, but sets a
      // browser cookie and redirects to its UI for an HTML pairing request.
      if (widget.url.path.startsWith('/auth/connect/')) {
        headers['Accept'] = 'text/html,application/xhtml+xml;q=0.9,*/*;q=0.8';
      }
      await sessionController.loadRequest(
        LoadRequestParams(uri: widget.url, headers: headers),
      );

      if (_disposed || run != _generation) {
        await sessionController.dispose();
        return;
      }
      if (!mounted) {
        await sessionController.dispose();
        return;
      }
      adopted = true;
      setState(() {
        _controller = sessionController;
        _error = null;
      });
    } catch (error) {
      if (controller != null && !adopted) {
        unawaited(controller.dispose().catchError((Object _) {}));
      }
      if (_disposed || run != _generation) {
        return;
      }
      _setError(_friendlyError(error));
    }
  }

  void _setError(String message) {
    if (!mounted || _disposed) {
      return;
    }
    setState(() {
      _error = message;
      _loading = false;
    });
  }

  void _reportLoadFailure(WorkshopOpenCodeLoadFailure failure) {
    if (_disposed) {
      return;
    }
    if (mounted) setState(() => _loading = false);
    try {
      widget.onLoadFailure?.call(failure);
    } catch (_) {
      // A host callback must not break native WebView2 event dispatch.
    }
  }

  String _friendlyError(Object error) {
    if (error is PlatformException &&
        error.code == 'webview2_runtime_unavailable') {
      return '未安装 Microsoft Edge WebView2 Runtime。请先安装 WebView2 Runtime，然后重试。';
    }
    return '无法启动内嵌 OpenCode 页面。请确认本机 OpenCode 服务已启动，并检查配对地址后重试。';
  }

  @override
  Widget build(BuildContext context) {
    final String? error = _error;
    if (error != null) {
      return _WorkshopOpenCodeErrorView(
        message: error,
        onRetry: () => unawaited(_restart()),
      );
    }

    final WindowsWebViewController? controller = _controller;
    return Stack(
      fit: StackFit.expand,
      children: [
        if (controller == null)
          ColoredBox(
            color:
                widget.backgroundColor ?? Theme.of(context).colorScheme.surface,
            child: const Center(child: CircularProgressIndicator()),
          )
        else
          KeyedSubtree(
            key: ValueKey<int>(_generation),
            child: WindowsWebViewWidget(
              WindowsWebViewWidgetCreationParams(controller: controller),
            ).build(context),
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

class _WorkshopOpenCodeErrorView extends StatelessWidget {
  const _WorkshopOpenCodeErrorView({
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
