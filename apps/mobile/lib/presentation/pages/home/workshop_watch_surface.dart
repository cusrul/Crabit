import 'package:flutter/material.dart';

import '../../widgets/watch_viewport.dart';
import 'workshop_preview_feed.dart';

typedef WorkshopWatchModelBuilder = Widget Function(
  BuildContext context,
  ValueChanged<String> onFailed,
);

class WorkshopWatchLoading extends StatelessWidget {
  const WorkshopWatchLoading({super.key});

  @override
  Widget build(BuildContext context) => ColoredBox(
        color: Colors.black,
        child: Center(
          child: Text(
            '正在加载 3D 手表…',
            style: Theme.of(context)
                .textTheme
                .bodySmall
                ?.copyWith(color: Colors.white70),
          ),
        ),
      );
}

class WorkshopWatchFailure extends StatelessWidget {
  const WorkshopWatchFailure({
    super.key,
    required this.detail,
    required this.onRetry,
  });

  final String detail;
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) => ColoredBox(
        color: Colors.black,
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const Icon(
                  Icons.watch_outlined,
                  size: 40,
                  color: Colors.white70,
                ),
                const SizedBox(height: 8),
                const Text(
                  '3D 手表预览暂不可用',
                  style: TextStyle(color: Colors.white),
                ),
                const SizedBox(height: 4),
                Text(
                  detail,
                  maxLines: 3,
                  overflow: TextOverflow.ellipsis,
                  textAlign: TextAlign.center,
                  style: Theme.of(context)
                      .textTheme
                      .bodySmall
                      ?.copyWith(color: Colors.white70),
                ),
                const SizedBox(height: 8),
                OutlinedButton(
                  key: const Key('workshop-preview-retry'),
                  onPressed: onRetry,
                  child: const Text('重新加载 3D'),
                ),
              ],
            ),
          ),
        ),
      );
}

class WorkshopWatchSurface extends StatefulWidget {
  const WorkshopWatchSurface({
    super.key,
    required this.feed,
    required this.loading,
    this.active = true,
    this.onScroll,
    this.modelBuilder,
    this.resetToken,
  });

  final WorkshopPreviewFeed feed;
  final Widget loading;
  final bool active;
  final ValueChanged<double>? onScroll;
  final WorkshopWatchModelBuilder? modelBuilder;
  final Object? resetToken;

  @override
  State<WorkshopWatchSurface> createState() => _WorkshopWatchSurfaceState();
}

class _WorkshopWatchSurfaceState extends State<WorkshopWatchSurface> {
  String? _error;
  int _epoch = 0;

  @override
  void didUpdateWidget(WorkshopWatchSurface oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.resetToken != widget.resetToken) {
      _error = null;
      _epoch++;
    }
  }

  void _failed(String error) {
    if (!mounted) return;
    setState(() => _error = error);
  }

  void _retry() {
    setState(() {
      _error = null;
      _epoch++;
    });
  }

  @override
  Widget build(BuildContext context) {
    final error = _error;
    if (error != null) {
      return WorkshopWatchFailure(detail: error, onRetry: _retry);
    }
    final builder = widget.modelBuilder;
    return KeyedSubtree(
      key: ValueKey(_epoch),
      child: builder != null
          ? builder(context, _failed)
          : WatchViewport(
              key: ValueKey('workshop-watch-viewport-$_epoch'),
              active: widget.active,
              feed: widget.feed,
              onScroll: widget.onScroll,
              loadingFallback: widget.loading,
              onModelFailed: _failed,
            ),
    );
  }
}
