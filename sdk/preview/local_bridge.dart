// Trusted local development only. Run the Linux preview from the same host
// (or via wsl.exe on Windows). A connection owns one NanoUI process.
import 'dart:async';
import 'dart:collection';
import 'dart:io';

const frameBytes = 128 * 64 ~/ 8;
const events = {'UP', 'DOWN', 'LEFT', 'RIGHT', 'OK', 'BACK', 'OK_LONG'};
const frameInterval = Duration(microseconds: 16667);

Future<void> servePreview(WebSocket socket, List<String> command) async {
  Process? child;
  StreamSubscription<dynamic>? input;
  StreamIterator<List<int>>? output;
  Timer? ticks;
  final done = Completer<void>();
  void stop() {
    if (!done.isCompleted) done.complete();
  }

  try {
    final process = await Process.start(command.first, [
      ...command.skip(1),
      '--stream',
    ]);
    child = process;
    process.stderr.listen(stderr.add);
    unawaited(process.exitCode.then((_) => stop()));
    final iterator = StreamIterator(process.stdout);
    output = iterator;
    final pending = <int>[];
    var busy = true;
    final queuedEvents = Queue<(String, int?)>();
    List<int>? previous;

    Future<void> frame() async {
      while (pending.length < frameBytes) {
        if (!await iterator.moveNext()) throw StateError('Preview exited');
        pending.addAll(iterator.current);
      }
      final pixels = pending.sublist(0, frameBytes);
      pending.removeRange(0, frameBytes);
      final old = previous;
      if (old == null ||
          Iterable<int>.generate(frameBytes).any((i) => old[i] != pixels[i])) {
        socket.add(pixels);
        previous = pixels;
      }
    }

    Future<void> send(String event, int? ack) async {
      busy = true;
      try {
        process.stdin.writeln(event);
        await frame().timeout(const Duration(seconds: 2));
        if (ack != null) socket.add('ack:$ack');
      } catch (_) {
        stop();
      } finally {
        busy = false;
      }
    }

    input = socket.listen(
      (message) {
        final match = ephemeralEvent(message);
        if (match == null) {
          stop();
        } else if (queuedEvents.length < 8) {
          queuedEvents.addLast(match);
        }
        // Drop excess valid events rather than ending the local session.
      },
      onDone: stop,
      onError: (Object _) => stop(),
      cancelOnError: true,
    );
    // A container-backed preview may need a cold native build before frame 1.
    await Future.any([
      frame(),
      done.future,
    ]).timeout(const Duration(seconds: 150));
    if (done.isCompleted) return;
    busy = false;
    ticks = Timer.periodic(frameInterval, (_) {
      if (busy || done.isCompleted) return;
      final (event, ack) = queuedEvents.isEmpty
          ? ('TICK', null)
          : queuedEvents.removeFirst();
      unawaited(send(event, ack));
    });
    await done.future;
  } finally {
    ticks?.cancel();
    final process = child;
    if (process != null) {
      try {
        // Closing the host pipe sends EOF through Docker's attached stdin.
        await process.stdin.close().timeout(const Duration(seconds: 1));
        await process.exitCode.timeout(const Duration(seconds: 1));
      } catch (_) {
        process.kill();
      }
    }
    await input?.cancel();
    await output?.cancel();
    unawaited(socket.close());
  }
}

(String, int?)? ephemeralEvent(Object? message) {
  if (message is! String) return null;
  if (events.contains(message)) return (message, null);
  final match = RegExp(r'^key:([1-9]\d{0,8}):([A-Z_]+)$').firstMatch(message);
  if (match == null || !events.contains(match[2])) return null;
  return (match[2]!, int.parse(match[1]!));
}

Future<void> main(List<String> args) async {
  // The smoke test uses an ephemeral port without interrupting the GUI bridge.
  var ephemeral = false;
  String? host;
  String? code;
  while (args.isNotEmpty) {
    final option = args.first;
    if (option == '--ephemeral-port') {
      ephemeral = true;
      args = args.sublist(1);
    } else if (option == '--host' || option == '--code') {
      if (args.length < 2 || args[1].isEmpty) {
        stderr.writeln(
          'Usage: dart local_bridge.dart '
          '[--ephemeral-port] [--host ADDR] [--code CODE] '
          '<preview command> [args...]',
        );
        exitCode = 2;
        return;
      }
      if (option == '--host') {
        host = args[1];
      } else {
        code = args[1];
      }
      args = args.sublist(2);
    } else {
      break;
    }
  }
  if (args.isEmpty) {
    stderr.writeln(
      'Usage: dart local_bridge.dart '
      '[--ephemeral-port] [--host ADDR] [--code CODE] '
      '<preview command> [args...]',
    );
    exitCode = 2;
    return;
  }
  final server = await HttpServer.bind(
    host ?? InternetAddress.loopbackIPv4,
    ephemeral ? 0 : 8765,
  );
  final address = host == null
      ? '127.0.0.1'
      : host.contains(':') && !host.startsWith('[')
      ? '[$host]'
      : host;
  final query = code == null ? '' : '?code=${Uri.encodeQueryComponent(code)}';
  stdout.writeln(
    'Local Crabit preview: ws://$address:${server.port}/preview$query',
  );
  var active = false;
  await for (final request in server) {
    // A code makes the listener safe to bind beyond loopback; a wrong or
    // missing code is refused before the busy check.
    final authorized =
        code == null || request.uri.queryParameters['code'] == code;
    if (!authorized ||
        request.uri.path != '/preview' ||
        request.headers.value('origin') != null ||
        !WebSocketTransformer.isUpgradeRequest(request) ||
        active) {
      request.response.statusCode = authorized && active
          ? HttpStatus.serviceUnavailable
          : HttpStatus.forbidden;
      await request.response.close();
      continue;
    }
    active = true;
    unawaited(() async {
      try {
        await servePreview(await WebSocketTransformer.upgrade(request), args);
      } catch (error) {
        stderr.writeln('Preview ended: $error');
      } finally {
        active = false;
        // A workshop preview has exactly one owner. Shut down the listener
        // once that connection has released its attached container process.
        if (ephemeral) await server.close();
      }
    }());
  }
}
