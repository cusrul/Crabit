import 'dart:async';
import 'dart:convert';
import 'dart:io';

Future<void> main(List<String> command) async {
  final bridge = await Process.start(Platform.resolvedExecutable, [
    'sdk/preview/local_bridge.dart',
    '--ephemeral-port',
    ...command,
  ]);
  bridge.stderr.listen(stderr.add);
  final ready = bridge.stdout
      .transform(utf8.decoder)
      .transform(const LineSplitter())
      .first
      .timeout(const Duration(seconds: 10));
  WebSocket? socket;
  StreamIterator<dynamic>? frames;
  try {
    final url = (await ready).split(' ').last;
    socket = await WebSocket.connect(url);
    final received = StreamIterator<dynamic>(socket);
    frames = received;
    var latestFrame = '';
    Future<Object> message(Duration timeout) async {
      if (!await received.moveNext().timeout(timeout)) {
        throw StateError('Unexpected EOF');
      }
      final value = received.current;
      if (value is String && value.startsWith('ack:')) return value;
      if (value is! List<int> || value.length != 1024) {
        throw StateError('Expected a 1 KiB binary frame');
      }
      latestFrame = value.join(',');
      return value;
    }

    Future<String> frame({
      Duration timeout = const Duration(seconds: 5),
    }) async {
      while (await message(timeout) is String) {}
      return latestFrame;
    }

    Future<String> key(int id, String event) async {
      socket!.add('key:$id:$event');
      while (await message(const Duration(seconds: 5)) != 'ack:$id') {}
      return latestFrame;
    }

    final initial = await frame(timeout: const Duration(seconds: 150));
    socket.add('RIGHT');
    final focusFrames = {initial};
    for (var i = 0; i < 3; i++) {
      focusFrames.add(await frame());
    }
    if (focusFrames.length != 4) {
      throw StateError('One focus move should render multiple distinct frames');
    }
    socket.add('LEFT');
    // Wait until the focus outline settles on the original Run/Pause button.
    for (var i = 0; ; i++) {
      if (await frame() == initial) break;
      if (i == 119) throw StateError('Focus did not return to Run/Pause');
    }
    final running = await key(1, 'OK');
    final countdown = await frame();
    final launcher = await key(2, 'BACK');
    if ({initial, running, countdown, launcher}.length != 4) {
      throw StateError('Expected distinct Timer frames');
    }
    print(
      'Local bridge: multi-frame focus animation, OK, timer and BACK passed',
    );
  } finally {
    await frames?.cancel();
    if (socket != null) unawaited(socket.close());
    bridge.kill();
    await bridge.exitCode;
  }
}
