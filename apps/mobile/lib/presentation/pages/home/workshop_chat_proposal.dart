import 'dart:async';

import 'package:flutter/material.dart';

import 'workshop_runtime.dart';

/// Shows the single phone-write proposal offered by the LAN authoring chat.
///
/// A proposal only names an already-built release and its manifest digest.
/// Merely showing it never opens the OTG flow: the phone user must tap the
/// open button, and the existing writer still checks the watch, shows its
/// plan and asks for the usual confirmation before any write.
class WorkshopChatProposalCard extends StatefulWidget {
  const WorkshopChatProposalCard({
    super.key,
    required this.proposals,
    this.enabled = true,
    this.onOpen,
  });

  final WorkshopChatProposals proposals;
  final bool enabled;

  /// Runs after the user taps open and the backend hands over the cached
  /// release. Null means this platform cannot reach the OTG writer.
  final Future<void> Function(WorkshopChatRelease release)? onOpen;

  @override
  State<WorkshopChatProposalCard> createState() =>
      _WorkshopChatProposalCardState();
}

class _WorkshopChatProposalCardState extends State<WorkshopChatProposalCard> {
  static const _pollInterval = Duration(seconds: 2);

  WorkshopChatProposal? _proposal;
  Timer? _poll;
  bool _refreshing = false;
  bool _opening = false;
  bool _rejecting = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    if (widget.enabled) {
      unawaited(_refresh());
      _poll = Timer.periodic(_pollInterval, (_) => unawaited(_refresh()));
    }
  }

  @override
  void didUpdateWidget(covariant WorkshopChatProposalCard oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.enabled && !oldWidget.enabled) {
      unawaited(_refresh());
      _poll ??= Timer.periodic(_pollInterval, (_) => unawaited(_refresh()));
    } else if (!widget.enabled && oldWidget.enabled) {
      _poll?.cancel();
      _poll = null;
      if (_proposal != null || _error != null) {
        setState(() {
          _proposal = null;
          _error = null;
        });
      }
    }
  }

  @override
  void dispose() {
    _poll?.cancel();
    super.dispose();
  }

  Future<void> _refresh() async {
    if (!mounted || !widget.enabled || _refreshing || _opening || _rejecting) {
      return;
    }
    _refreshing = true;
    try {
      final proposal = await widget.proposals.pendingChatProposal();
      if (!mounted || !widget.enabled) return;
      setState(() {
        _proposal = proposal;
        _error = null;
      });
    } on Object catch (error) {
      if (!mounted || !widget.enabled) return;
      setState(() => _error = '$error');
    } finally {
      _refreshing = false;
    }
  }

  Future<void> _open() async {
    final proposal = _proposal;
    final proposals = widget.proposals;
    if (proposal == null ||
        widget.onOpen == null ||
        !widget.enabled ||
        _opening ||
        _rejecting) {
      return;
    }
    setState(() {
      _opening = true;
      _error = null;
    });
    try {
      final release = await proposals.openChatProposal(proposal.id);
      if (!mounted) return;
      setState(() => _proposal = null);
      if (!widget.enabled) return;
      if (!identical(widget.proposals, proposals)) {
        setState(() => _error = '创作会话已更换，未打开写入流程。');
        return;
      }
      final onOpen = widget.onOpen;
      if (onOpen == null) return;
      await onOpen(release);
    } on Object catch (error) {
      if (!mounted) return;
      setState(() => _error = '$error');
      await _refresh();
    } finally {
      if (mounted) setState(() => _opening = false);
    }
  }

  Future<void> _reject() async {
    final proposal = _proposal;
    if (proposal == null || _opening || _rejecting) return;
    setState(() {
      _rejecting = true;
      _error = null;
    });
    try {
      await widget.proposals.rejectChatProposal(proposal.id);
      if (!mounted) return;
      setState(() => _proposal = null);
    } on Object catch (error) {
      if (!mounted) return;
      setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _rejecting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final proposal = _proposal;
    if (proposal == null) {
      final error = _error;
      if (error == null) return const SizedBox.shrink();
      return Padding(
        padding: const EdgeInsets.fromLTRB(12, 8, 12, 0),
        child: Text(
          error,
          style: TextStyle(color: Theme.of(context).colorScheme.error),
        ),
      );
    }
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final canOpen = widget.onOpen != null && !_opening && !_rejecting;
    return Container(
      key: const Key('workshop-chat-proposal'),
      margin: const EdgeInsets.fromLTRB(12, 8, 12, 4),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: colors.secondaryContainer,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: colors.outlineVariant),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Icon(Icons.system_update_alt, size: 18, color: colors.primary),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  'OpenCode 建议写入一个已打包版本',
                  style: theme.textTheme.titleSmall,
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          SelectableText(
            proposal.tag,
            key: const Key('workshop-chat-proposal-tag'),
            style: theme.textTheme.bodyMedium?.copyWith(
              fontWeight: FontWeight.w600,
            ),
          ),
          const SizedBox(height: 2),
          SelectableText(
            '清单 SHA-256：${proposal.manifestSha256}',
            style: theme.textTheme.bodySmall?.copyWith(
              color: colors.onSecondaryContainer,
            ),
          ),
          const SizedBox(height: 6),
          Text(
            widget.onOpen == null
                ? '写入流程只能在 Android 手机上打开；电脑不会代写。'
                : '只会在你点开后进入手机 OTG 写入；仍需检查手表并确认计划。',
            style: theme.textTheme.bodySmall?.copyWith(
              color: colors.onSecondaryContainer,
            ),
          ),
          const SizedBox(height: 8),
          Wrap(
            alignment: WrapAlignment.end,
            spacing: 8,
            children: [
              TextButton(
                key: const Key('workshop-chat-proposal-reject'),
                onPressed: _opening || _rejecting ? null : () => unawaited(_reject()),
                child: const Text('忽略'),
              ),
              FilledButton(
                key: const Key('workshop-chat-proposal-open'),
                onPressed: canOpen ? () => unawaited(_open()) : null,
                child: Text(_opening ? '正在核对…' : '打开 OTG 写入'),
              ),
            ],
          ),
          if (_error != null) ...[
            const SizedBox(height: 6),
            Text(
              _error!,
              style: TextStyle(color: colors.error),
            ),
          ],
        ],
      ),
    );
  }
}
