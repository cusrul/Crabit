import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import '../usb/usb_keyboard_vocabulary.dart';
import '../usb/usb_script_protocol.dart';

const deepSeekEndpoint = 'https://api.deepseek.com/chat/completions';
const deepSeekModels = ['deepseek-flash', 'deepseek-v4-pro'];
const _maxRequestBytes = 128 * 1024;
const _maxReplyBytes = 256 * 1024;

typedef DeepSeekPost = Future<({int status, String body})> Function(
  Uri endpoint,
  Map<String, String> headers,
  String body,
  DeepSeekCancelToken? cancelToken,
);

class DeepSeekCancelToken {
  bool _cancelled = false;
  HttpClient? _client;

  bool get cancelled => _cancelled;

  void cancel() {
    _cancelled = true;
    _client?.close(force: true);
  }

  void _attach(HttpClient client) {
    if (_cancelled) {
      client.close(force: true);
      return;
    }
    _client = client;
  }

  void _detach(HttpClient client) {
    if (identical(_client, client)) _client = null;
  }
}

class DeepSeekMessage {
  const DeepSeekMessage({required this.role, required this.content});

  final String role;
  final String content;

  Map<String, String> toJson() => {'role': role, 'content': content};
}

abstract interface class ScriptWritingClient {
  Future<String> write({
    required String model,
    required String apiKey,
    required List<DeepSeekMessage> messages,
    DeepSeekCancelToken? cancelToken,
  });
}

class DeepSeekScriptClient implements ScriptWritingClient {
  DeepSeekScriptClient({
    DeepSeekPost? post,
    Uri? endpoint,
    this.timeout = const Duration(seconds: 60),
  })  : _post = post ??
            ((endpoint, headers, body, token) =>
                _httpPost(endpoint, headers, body, token, timeout)),
        endpoint = endpoint ?? Uri.parse(deepSeekEndpoint);

  final DeepSeekPost _post;
  final Uri endpoint;
  final Duration timeout;

  @override
  Future<String> write({
    required String model,
    required String apiKey,
    required List<DeepSeekMessage> messages,
    DeepSeekCancelToken? cancelToken,
  }) async {
    final cleanModel = model.trim();
    if (!deepSeekModels.contains(cleanModel)) {
      throw const FormatException('模型名称无效。');
    }
    if (cancelToken?.cancelled ?? false) {
      throw const FormatException('生成已取消。');
    }
    final key = normalizeDeepSeekApiKey(apiKey);
    if (messages.isEmpty) throw const FormatException('没有可发送的内容。');
    final payload = jsonEncode({
      'model': cleanModel,
      'messages': [for (final message in messages) message.toJson()],
      'stream': false,
      'temperature': 0.2,
      'max_tokens': 2048,
      'thinking': {'type': 'disabled'},
    });
    if (utf8.encode(payload).length > _maxRequestBytes) {
      throw const FormatException('AI 请求内容过长。');
    }
    final result = await _post(
      endpoint,
      {
        'Authorization': 'Bearer $key',
        'Content-Type': 'application/json',
        'Accept': 'application/json',
      },
      payload,
      cancelToken,
    ).timeout(timeout);
    if (cancelToken?.cancelled ?? false) {
      throw const FormatException('生成已取消。');
    }
    if (result.status < 200 || result.status >= 300) {
      throw StateError('DeepSeek 请求失败（HTTP ${result.status}）。');
    }
    if (utf8.encode(result.body).length > _maxReplyBytes) {
      throw const FormatException('DeepSeek 回复过长。');
    }
    final Object? decoded;
    try {
      decoded = jsonDecode(result.body);
    } on FormatException {
      throw const FormatException('DeepSeek 回复不是有效 JSON。');
    }
    if (decoded is! Map) throw const FormatException('DeepSeek 回复格式无效。');
    final choices = decoded['choices'];
    if (choices is! List || choices.isEmpty) {
      throw const FormatException('DeepSeek 回复没有内容。');
    }
    final first = choices.first;
    if (first is! Map) throw const FormatException('DeepSeek 回复格式无效。');
    final finishReason = first['finish_reason'];
    if (finishReason != 'stop') {
      final reason = finishReason is String && finishReason.isNotEmpty
          ? finishReason
          : 'missing';
      throw FormatException('DeepSeek 未正常完成（$reason）。');
    }
    final message = first['message'];
    if (message is! Map) throw const FormatException('DeepSeek 回复格式无效。');
    final content = message['content'];
    if (content is! String || content.trim().isEmpty) {
      throw const FormatException('DeepSeek 没有返回脚本。');
    }
    return content;
  }

  static Future<({int status, String body})> _httpPost(
    Uri endpoint,
    Map<String, String> headers,
    String body,
    DeepSeekCancelToken? cancelToken,
    Duration timeout,
  ) async {
    final client = HttpClient()
      ..connectionTimeout = const Duration(seconds: 30);
    cancelToken?._attach(client);
    try {
      final request = await client.postUrl(endpoint);
      headers.forEach(request.headers.set);
      final bytes = utf8.encode(body);
      request.contentLength = bytes.length;
      request.add(bytes);
      final response = await request.close().timeout(
        timeout,
        onTimeout: () {
          client.close(force: true);
          throw TimeoutException('DeepSeek 请求超时。');
        },
      );
      final builder = BytesBuilder(copy: false);
      await for (final chunk in response) {
        if (cancelToken?.cancelled ?? false) {
          throw const FormatException('生成已取消。');
        }
        if (builder.length + chunk.length > _maxReplyBytes) {
          throw const FormatException('DeepSeek 回复过长。');
        }
        builder.add(chunk);
      }
      return (
        status: response.statusCode,
        body: utf8.decode(builder.takeBytes(), allowMalformed: true),
      );
    } on Object {
      if (cancelToken?.cancelled ?? false) {
        throw const FormatException('生成已取消。');
      }
      rethrow;
    } finally {
      cancelToken?._detach(client);
      client.close(force: true);
    }
  }
}

String normalizeDeepSeekApiKey(String apiKey) {
  final key = apiKey.trim();
  if (key.isEmpty ||
      key.length > 256 ||
      key.contains('\n') ||
      key.contains('\r')) {
    throw const FormatException('API Key 无效。');
  }
  return key;
}

String extractScriptFromReply(String reply) {
  final match =
      RegExp(r'```([A-Za-z0-9_-]*)\s*\n([\s\S]*?)```').firstMatch(reply);
  if (match != null) return match.group(2)!.trim();
  return reply.trim();
}

class ScriptProposal {
  const ScriptProposal(this.script, this.start, this.end);

  final String script;
  final int start;
  final int end;
}

ScriptProposal? findScriptProposal(String reply) {
  ScriptProposal? proposal;
  String? fence;
  var fenceLength = 0;
  var proposalStart = -1;
  var contentStart = -1;
  var offset = 0;
  final lines = RegExp(r'[^\r\n]*(?:\r\n|\r|\n|$)').allMatches(reply);
  for (final lineMatch in lines) {
    final raw = lineMatch.group(0)!;
    if (raw.isEmpty) continue;
    final line = raw.replaceFirst(RegExp(r'[\r\n]+$'), '');
    var unwrapped = line.replaceFirst(RegExp(r'^(?:[ \t]*>[ \t]?)+'), '');
    unwrapped =
        unwrapped.replaceFirst(RegExp(r'^[ \t]*(?:[-+*]|\d+[.)])[ \t]+'), '');
    final marker = RegExp(r'^[ \t]*(`{3,}|~{3,})(.*)$').firstMatch(unwrapped);
    if (fence == null) {
      if (marker != null) {
        final ticks = marker.group(1)!;
        fence = ticks[0];
        fenceLength = ticks.length;
        if (RegExp(r'^```usbscript[ \t]*$').hasMatch(line) &&
            raw.length > line.length) {
          proposalStart = offset;
          contentStart = offset + raw.length;
        }
      }
    } else if (marker != null &&
        marker.group(1)![0] == fence &&
        marker.group(1)!.length >= fenceLength &&
        marker.group(2)!.trim().isEmpty) {
      if (proposalStart >= 0) {
        if (!RegExp(r'^```[ \t]*$').hasMatch(line)) return null;
        final script = reply.substring(contentStart, offset).trim();
        if (script.isEmpty || proposal != null) return null;
        proposal = ScriptProposal(script, proposalStart, offset + line.length);
        proposalStart = -1;
      }
      fence = null;
    }
    offset += raw.length;
  }
  if (proposalStart >= 0) return null;
  return proposal;
}

String? extractScriptProposal(String reply) =>
    findScriptProposal(reply)?.script;

String scriptProposalExplanation(String reply, ScriptProposal proposal) {
  final before = reply.substring(0, proposal.start).trimRight();
  final after = reply.substring(proposal.end).trimLeft();
  if (before.isEmpty) return after.trimRight();
  if (after.isEmpty) return before.trimLeft();
  return '${before.trimLeft()}\n\n${after.trimRight()}';
}

String buildScriptSystemPrompt({String currentScript = '',
    UsbKeyboardCapability capability = UsbKeyboardCapability.legacy}) {
  final draft = currentScript.trim().isEmpty
      ? 'The sandbox draft is currently empty.'
      : 'Current sandbox draft (modify it only when the user asks):\n$currentScript';
  final keys = capability == UsbKeyboardCapability.standardV1
      ? '''
- Keyboard capability standard-v1. Named keys: ${usbStandardKeys.keys.join(' ')}.
- Modifiers: ${usbStandardModifiers.keys.join(' ')}. Use a modifier alone or
  combine modifiers with one printable key or supported name, separated by
  spaces or +. GUI and WIN alone press the physical Windows key.
  GUI r opens Run, not Start.
'''
      : '''
- Named keys: ENTER TAB ESC BACKSPACE SPACE UP DOWN LEFT RIGHT DELETE HOME END.
- Modifier chords: CTRL|ALT|SHIFT|GUI followed by one printable key or a
  supported key name, for example "CTRL a" or "GUI ENTER".
- A standalone GUI (physical Windows/Win key) is unsupported; never output it.
  On Windows, for benign Start-menu workflows, CTRL ESC can open Start as an
  equivalent UI action, not the same key. If the user insists on the physical
  Win key, explain it is unsupported; do not silently substitute or propose it.
  GUI r opens Run, not Start, and must not substitute for opening Start.
''';
  return '''
你是 Crabit 的 USB 键盘脚本助手。用用户的语言自然交流，帮助用户编写、解释和改进键盘脚本。
你能看到当前草稿和最近的对话。不要协作做攻击操作。
解释或讨论时正常回答，不替换草稿；只有用户明确要求修改时，保留无关内容，
先说明预期效果，再提供恰好一个包含完整草稿的 ```usbscript 代码块。
解释或回答问题时不要用保留的 usbscript 代码围栏展示示例，请使用普通文本或其他代码围栏。
允许普通 GUI 应用启动；不要提供终端攻击载荷或协助提权、窃取、漏洞利用和规避等受限操作。

仅支持 ASCII 键盘输入，不支持鼠标。遵守应用限制，不要发明指令：
- ASCII only, at most 512 bytes total, at most 128 bytes per line.
- At most 128 actions and at most 30 seconds estimated runtime.
- Commands include STRING <printable ASCII> and DELAY <0..30000>.
$keys

$draft

This sandbox is only for text review. Never claim its text was saved, uploaded
to a watch, or executed.
''';
}
