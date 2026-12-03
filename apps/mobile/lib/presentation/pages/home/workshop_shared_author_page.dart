import 'dart:async';

import 'package:flutter/material.dart';

import 'remote_workshop_runtime.dart';
import 'workshop_author_preview_controller.dart';
import 'workshop_chat_proposal.dart';
import 'workshop_opencode_pane.dart';
import 'workshop_preview_feed.dart';
import 'workshop_runtime.dart';
import 'workshop_watch_surface.dart';

typedef WorkshopSharedAuthorRuntimeFactory = WorkshopAuthorRuntimeFactory;

typedef WorkshopSharedModelPreviewBuilder = Widget Function(
  BuildContext context,
  WorkshopPreviewFeed feed,
);

/// The Windows side of the LAN shared OpenCode session.
///
/// This is deliberately separate from the local WSL runtime that owns the main
/// workshop window. It attaches to the already running LAN backend and renders
/// the same shared web page and the same AI-owned preview candidate that the
/// phone uses. Closing this page detaches only this page; it never stops the
/// LAN backend or its container.
class WorkshopSharedAuthorPage extends StatefulWidget {
  const WorkshopSharedAuthorPage({
    super.key,
    required this.api,
    required this.token,
    this.page,
    this.singleOwner = false,
    this.onClose,
    this.showHeader = true,
    this.footer,
    this.showWeb = true,
    this.onOpenWeb,
    this.openWebError,
    this.runtimeFactory,
    @visibleForTesting this.modelPreviewBuilder,
    @visibleForTesting this.debugWebViewBuilder,
  });

  final Uri api;
  final String token;

  /// One-time authoring link. Null while only the preview is attached; the
  /// link is fetched on demand because it expires after a minute.
  final Uri? page;

  /// True when the page is the desktop entry of the one loopback owner.
  final bool singleOwner;

  /// Closes this page without leaving the workshop window it is embedded in.
  final VoidCallback? onClose;

  /// False when the workshop window already supplies the top bar.
  final bool showHeader;

  /// Extra controls under the preview. The single-owner window puts its
  /// firmware and sharing settings here so the preview stays on the left.
  final Widget? footer;

  /// False shows one "打开创作页" action instead of the OpenCode WebView.
  final bool showWeb;

  /// Reveals the OpenCode WebView in place, without leaving this page.
  final VoidCallback? onOpenWeb;

  /// Why the last open attempt failed; shown beside the open action.
  final String? openWebError;

  /// Replaces [RemoteWorkshopRuntime] in tests only.
  @visibleForTesting
  final WorkshopSharedAuthorRuntimeFactory? runtimeFactory;

  /// Replaces the native 3D watch surface in tests only.
  @visibleForTesting
  final WorkshopSharedModelPreviewBuilder? modelPreviewBuilder;

  /// Replaces the native OpenCode WebView in tests only.
  @visibleForTesting
  final WorkshopOpenCodeDebugWebViewBuilder? debugWebViewBuilder;

  @override
  State<WorkshopSharedAuthorPage> createState() =>
      _WorkshopSharedAuthorPageState();
}

class _WorkshopSharedAuthorPageState extends State<WorkshopSharedAuthorPage> {
  late final WorkshopAuthorPreviewController _controller =
      WorkshopAuthorPreviewController(
    api: widget.api,
    token: widget.token,
    runtimeFactory: widget.runtimeFactory ?? _defaultRuntimeFactory,
  );

  static WorkshopRuntime _defaultRuntimeFactory(Uri api, String token) =>
      RemoteWorkshopRuntime(api, token);

  @override
  void initState() {
    super.initState();
    _controller.addListener(_controllerChanged);
    unawaited(_controller.start());
  }

  @override
  void dispose() {
    _controller.removeListener(_controllerChanged);
    _controller.dispose();
    super.dispose();
  }

  void _controllerChanged() {
    if (mounted) setState(() {});
  }

  Widget _previewView(WorkshopAuthorPreviewState state) {
    return WorkshopWatchSurface(
      feed: _controller.feed,
      loading: const WorkshopWatchLoading(),
      resetToken: state.lastVersion ?? '',
      modelBuilder: switch (widget.modelPreviewBuilder) {
        final builder? => (context, _) => builder(context, _controller.feed),
        _ => null,
      },
    );
  }

  Widget _previewDetails(
    ThemeData theme,
    WorkshopAuthorPreviewState state,
  ) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        SelectableText(
          state.status,
          key: const Key('workshop-shared-author-status'),
          textAlign: TextAlign.center,
          style: theme.textTheme.bodySmall,
        ),
        const SizedBox(height: 8),
        Text(
          '在手表模型上操作：上/下、短按确认、长按返回。',
          key: const Key('workshop-shared-model-hint'),
          textAlign: TextAlign.center,
          style: theme.textTheme.bodySmall,
        ),
        if (state.previewDropped || state.reconnecting) ...[
          const SizedBox(height: 4),
          Center(
            child: OutlinedButton(
              key: const Key('workshop-shared-reconnect-preview'),
              onPressed: state.reconnecting ? null : _controller.reconnectPreview,
              child: const Text('重新连接预览'),
            ),
          ),
        ],
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final state = _controller.state;
    final Object? proposalSource = _controller.author;
    final footer = widget.footer;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (widget.showHeader) ...[
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 8, 4, 4),
            child: Row(
              children: [
                const Expanded(child: Text('共享 OpenCode 创作（本机工坊）')),
                IconButton(
                  tooltip: '关闭',
                  onPressed:
                      widget.onClose ?? () => Navigator.of(context).pop(),
                  icon: const Icon(Icons.close),
                ),
              ],
            ),
          ),
          const Divider(height: 1),
        ],
        Expanded(
          child: Row(
            children: [
              Expanded(
                child: SingleChildScrollView(
                  padding: const EdgeInsets.all(12),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Text('手表预览', style: theme.textTheme.labelLarge),
                      const SizedBox(height: 8),
                      Center(
                        child: ConstrainedBox(
                          constraints: BoxConstraints(
                            maxWidth: (MediaQuery.sizeOf(context).height * 0.3)
                                    .clamp(120.0, 240.0) *
                                1.6,
                          ),
                          child: AspectRatio(
                            aspectRatio: 1.6,
                            child: _previewView(state),
                          ),
                        ),
                      ),
                      const SizedBox(height: 8),
                      _previewDetails(theme, state),
                      if (footer != null) ...[
                        const SizedBox(height: 12),
                        footer,
                      ],
                    ],
                  ),
                ),
              ),
              const VerticalDivider(width: 1),
              Expanded(
                flex: 2,
                child: widget.showWeb && widget.page != null
                    ? Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          if (widget.singleOwner)
                            SizedBox(
                              height: 36,
                              child: Row(
                                children: [
                                  const SizedBox(width: 12),
                                  Expanded(
                                    child: Text(
                                      'OpenCode',
                                      style: theme.textTheme.labelMedium,
                                    ),
                                  ),
                                  IconButton(
                                    key: const Key(
                                        'workshop-shared-refresh-web'),
                                    tooltip: '重新打开创作页',
                                    visualDensity: VisualDensity.compact,
                                    onPressed: widget.onOpenWeb,
                                    icon: const Icon(Icons.refresh, size: 18),
                                  ),
                                ],
                              ),
                            ),
                          if (proposalSource is WorkshopChatProposals &&
                              proposalSource is! WorkshopAuthorWebSession)
                            WorkshopChatProposalCard(
                              proposals: proposalSource,
                              enabled: true,
                              onOpen: null,
                            ),
                          Expanded(
                            child: WorkshopOpenCodePane(
                              url: widget.page!,
                              backendOrigin: widget.api,
                              // ignore: invalid_use_of_visible_for_testing_member
                              debugWebViewBuilder: widget.debugWebViewBuilder,
                            ),
                          ),
                        ],
                      )
                    : widget.showWeb
                        ? const Center(child: CircularProgressIndicator())
                        : Center(
                            child: Padding(
                              padding: const EdgeInsets.all(24),
                              child: Column(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Text(
                                    state.hasSession
                                        ? 'OpenCode 已连接，点下面打开。'
                                        : state.status,
                                    textAlign: TextAlign.center,
                                  ),
                                  const SizedBox(height: 12),
                                  FilledButton.icon(
                                    key: const Key('workshop-shared-open-web'),
                                    onPressed: state.hasSession
                                        ? widget.onOpenWeb
                                        : null,
                                    icon: const Icon(Icons.open_in_new),
                                    label: const Text('打开创作页'),
                                  ),
                                  if (widget.openWebError
                                      case final error?) ...[
                                    const SizedBox(height: 8),
                                    Text(
                                      '打不开创作页：$error',
                                      key: const Key(
                                          'workshop-shared-open-error'),
                                      textAlign: TextAlign.center,
                                      style:
                                          theme.textTheme.bodySmall?.copyWith(
                                        color: theme.colorScheme.error,
                                      ),
                                    ),
                                  ],
                                ],
                              ),
                            ),
                          ),
              ),
            ],
          ),
        ),
      ],
    );
  }
}
