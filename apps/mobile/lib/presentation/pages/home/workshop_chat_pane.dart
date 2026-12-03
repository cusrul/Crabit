import 'dart:async';

import 'package:flutter/material.dart';

import 'workshop_runtime.dart';

/// Text-only OpenCode authoring for a phone.
///
/// The LAN backend owns the loopback-bound OpenCode container and forwards
/// just user text and completed assistant text. This pane never loads the
/// official web UI, a pairing link, a PTY, provider data or arbitrary URLs.
class WorkshopChatPane extends StatefulWidget {
  const WorkshopChatPane({
    super.key,
    required this.chat,
    this.enabled = true,
  });

  final WorkshopScopedChat chat;
  final bool enabled;

  @override
  State<WorkshopChatPane> createState() => _WorkshopChatPaneState();
}

class _WorkshopChatPaneState extends State<WorkshopChatPane> {
  static const _pollInterval = Duration(seconds: 2);
  static const _messageLimit = 4000;

  final _input = TextEditingController();
  final _scroll = ScrollController();
  final _messages = <WorkshopChatMessage>[];
  Timer? _poll;
  int _epoch = 0;
  bool _refreshing = false;
  bool _sending = false;
  bool _toggling = false;
  bool _started = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    _started = widget.chat.chatStarted;
    unawaited(_refresh());
    _poll = Timer.periodic(_pollInterval, (_) => unawaited(_refresh()));
  }

  @override
  void dispose() {
    _poll?.cancel();
    _input.dispose();
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _refresh() async {
    if (!mounted || _refreshing || !_started) return;
    final epoch = _epoch;
    _refreshing = true;
    try {
      final messages = await widget.chat.chatMessages();
      if (!mounted || epoch != _epoch) return;
      final added = messages.length != _messages.length;
      setState(() {
        _messages
          ..clear()
          ..addAll(messages);
        _started = true;
        _error = null;
      });
      if (added) _scrollToEnd();
    } on Object catch (error) {
      if (!mounted || epoch != _epoch) return;
      setState(() => _error = '$error');
    } finally {
      _refreshing = false;
    }
  }

  Future<void> _send() async {
    final text = _input.text.trim();
    if (!widget.enabled || _sending || text.isEmpty) return;
    setState(() {
      _sending = true;
      _error = null;
    });
    try {
      await widget.chat.sendChat(text);
      if (!mounted) return;
      _input.clear();
      await _refresh();
    } on Object catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  Future<void> _toggleSession() async {
    if (_sending || _toggling) return;
    setState(() {
      _toggling = true;
      _error = null;
    });
    try {
      if (_started) {
        await widget.chat.stopChat();
        if (!mounted) return;
        _epoch++;
        setState(() {
          _started = false;
          _messages.clear();
          _error = null;
        });
      } else {
        final started = await widget.chat.startChat();
        if (!mounted) return;
        _epoch++;
        setState(() => _started = started);
        if (started) await _refresh();
      }
    } on Object catch (error) {
      if (mounted) setState(() => _error = '$error');
    } finally {
      if (mounted) setState(() => _toggling = false);
    }
  }

  void _scrollToEnd() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!_scroll.hasClients) return;
      _scroll.jumpTo(_scroll.position.maxScrollExtent);
    });
  }

  @override
  Widget build(BuildContext context) {
    final colors = Theme.of(context).colorScheme;
    final textTheme = Theme.of(context).textTheme;
    final canType = widget.enabled && _started && !_sending;
    return Material(
      color: colors.surface,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
            child: Row(
              children: [
                Icon(Icons.chat_bubble_outline,
                    size: 18, color: colors.primary),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    _started ? 'OpenCode 文字创作' : 'OpenCode 创作已停止',
                    style: textTheme.titleSmall,
                  ),
                ),
                TextButton(
                  key: const Key('workshop-chat-toggle'),
                  onPressed: _sending || _toggling
                      ? null
                      : () => unawaited(_toggleSession()),
                  child: Text(_started ? '停止创作' : '重新启动'),
                ),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16),
            child: Text(
              '只通过电脑后端转发明文；不加载官方 OpenCode 网页，也不开放终端、配置或凭据。',
              style:
                  textTheme.bodySmall?.copyWith(color: colors.onSurfaceVariant),
            ),
          ),
          if (_error != null)
            Container(
              margin: const EdgeInsets.fromLTRB(16, 8, 16, 0),
              padding: const EdgeInsets.all(10),
              decoration: BoxDecoration(
                color: colors.errorContainer,
                borderRadius: BorderRadius.circular(10),
              ),
              child: Text(
                _error!,
                style: TextStyle(color: colors.onErrorContainer),
              ),
            ),
          Expanded(
            child: _messages.isEmpty
                ? Center(
                    child: Padding(
                      padding: const EdgeInsets.all(24),
                      child: Text(
                        _started
                            ? '向 OpenCode 描述想改的界面。\n例如：把时钟数字调大，并保持深色背景。'
                            : '创作会话已停止；当前草稿仍然保留。',
                        textAlign: TextAlign.center,
                        style: textTheme.bodyMedium
                            ?.copyWith(color: colors.onSurfaceVariant),
                      ),
                    ),
                  )
                : ListView.builder(
                    controller: _scroll,
                    padding: const EdgeInsets.all(16),
                    itemCount: _messages.length,
                    itemBuilder: (context, index) =>
                        _MessageBubble(message: _messages[index]),
                  ),
          ),
          const Divider(height: 1),
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 8, 12, 12),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.end,
              children: [
                Expanded(
                  child: TextField(
                    key: const Key('workshop-chat-input'),
                    controller: _input,
                    enabled: canType,
                    minLines: 1,
                    maxLines: 3,
                    maxLength: _messageLimit,
                    textInputAction: TextInputAction.newline,
                    decoration: const InputDecoration(
                      hintText: '描述要修改的界面…',
                      counterText: '',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                  ),
                ),
                const SizedBox(width: 8),
                IconButton.filled(
                  key: const Key('workshop-chat-send'),
                  tooltip: '发送',
                  onPressed: canType ? () => unawaited(_send()) : null,
                  icon: _sending
                      ? const SizedBox(
                          width: 18,
                          height: 18,
                          child: CircularProgressIndicator(strokeWidth: 2),
                        )
                      : const Icon(Icons.send),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _MessageBubble extends StatelessWidget {
  const _MessageBubble({required this.message});

  final WorkshopChatMessage message;

  @override
  Widget build(BuildContext context) {
    final colors = Theme.of(context).colorScheme;
    final mine = message.role == 'user';
    return Align(
      alignment: mine ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        constraints: const BoxConstraints(maxWidth: 620),
        margin: const EdgeInsets.only(bottom: 10),
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
        decoration: BoxDecoration(
          color:
              mine ? colors.primaryContainer : colors.surfaceContainerHighest,
          borderRadius: BorderRadius.circular(12),
        ),
        child: SelectableText(
          message.text,
          style: TextStyle(
            color: mine ? colors.onPrimaryContainer : colors.onSurface,
          ),
        ),
      ),
    );
  }
}
