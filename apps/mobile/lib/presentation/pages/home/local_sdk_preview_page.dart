import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';

/// Opt-in loopback-only development preview, independent of real-watch I/O.
class LocalSdkPreviewPage extends StatefulWidget {
  const LocalSdkPreviewPage({super.key});

  @override
  State<LocalSdkPreviewPage> createState() => _LocalSdkPreviewPageState();
}

class _LocalSdkPreviewPageState extends State<LocalSdkPreviewPage> {
  WebSocket? _socket;
  Uint8List? _frame;
  String _status = '连接本地预览…';

  @override
  void initState() {
    super.initState();
    unawaited(_connect());
  }

  Future<void> _connect() async {
    try {
      final socket = await WebSocket.connect('ws://127.0.0.1:8765/preview');
      if (!mounted) {
        unawaited(socket.close());
        return;
      }
      _socket = socket;
      await for (final message in socket) {
        if (message is! List<int> || message.length != 1024) break;
        if (!mounted) break;
        setState(() => _frame = Uint8List.fromList(message));
      }
    } catch (_) {
      // Connection failures are shown below; reopen the page to retry.
    } finally {
      final socket = _socket;
      _socket = null;
      if (socket != null) unawaited(socket.close());
      if (mounted) {
        setState(() {
          _frame = null;
          _status = '本地预览未连接。请检查桥接程序，再重新打开此页。';
        });
      }
    }
  }

  @override
  void dispose() {
    final socket = _socket;
    _socket = null;
    if (socket != null) unawaited(socket.close());
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final frame = _frame;
    return Scaffold(
      appBar: AppBar(title: const Text('SDK 本地试玩')),
      body: Center(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(16),
          child: Column(
            children: [
              if (frame == null)
                Text(_status)
              else ...[
                SizedBox(
                  width: 320,
                  child: AspectRatio(
                    aspectRatio: 2,
                    child: CustomPaint(painter: LocalSdkOledPainter(frame)),
                  ),
                ),
                Wrap(
                  spacing: 8,
                  children: [
                    for (final event in [
                      'UP',
                      'DOWN',
                      'LEFT',
                      'RIGHT',
                      'OK',
                      'BACK',
                      'OK_LONG',
                    ])
                      OutlinedButton(
                        onPressed: () => _socket?.add(event),
                        child: Text(event),
                      ),
                  ],
                ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}

class LocalSdkOledPainter extends CustomPainter {
  const LocalSdkOledPainter(this.frame);

  final Uint8List frame;

  @override
  void paint(Canvas canvas, Size size) {
    canvas.drawRect(Offset.zero & size, Paint()..color = Colors.black);
    canvas.save();
    canvas.scale(size.width / 128, size.height / 64);
    final lit = Paint()..color = Colors.white;
    for (var i = 0; i < 128 * 64; i++) {
      if ((frame[i ~/ 8] & (0x80 >> (i % 8))) != 0) {
        canvas.drawRect(
          Rect.fromLTWH((i % 128).toDouble(), (i ~/ 128).toDouble(), 1, 1),
          lit,
        );
      }
    }
    canvas.restore();
  }

  @override
  bool shouldRepaint(LocalSdkOledPainter oldDelegate) =>
      oldDelegate.frame != frame;
}
