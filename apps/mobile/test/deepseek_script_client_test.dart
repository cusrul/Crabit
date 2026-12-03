import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/core/scripts/deepseek_script_client.dart';
import 'package:crabit_watch_app/core/usb/usb_script_protocol.dart';

Map<String, Object?> _reply({
  String content = '```\nSTRING hello\n```',
  String? finishReason = 'stop',
}) =>
    {
      'id': 'chatcmpl-test',
      'object': 'chat.completion',
      'created': 1,
      'model': 'deepseek-flash',
      'choices': [
        {
          'index': 0,
          'message': {'role': 'assistant', 'content': content},
          'finish_reason': finishReason,
        },
      ],
      'usage': {
        'prompt_tokens': 10,
        'completion_tokens': 10,
        'total_tokens': 20,
      },
    };

void main() {
  test('AI prompt follows the active keyboard capability', () {
    final legacy = buildScriptSystemPrompt();
    final standard = buildScriptSystemPrompt(
        capability: UsbKeyboardCapability.standardV1);
    expect(legacy, contains('standalone GUI'));
    expect(legacy, isNot(contains('standard-v1')));
    expect(standard, contains('standard-v1'));
    expect(standard, contains('GUI and WIN alone'));
    expect(standard, isNot(contains('standalone GUI')));
    expect(standard, contains('KP_ENTER'));
    for (final prompt in [legacy, standard]) {
      expect(prompt, contains('STRING <printable ASCII>'));
      expect(prompt, contains('DELAY <0..30000>'));
    }
  });
  test('sends the session key only in the Authorization header', () async {
    Uri? endpoint;
    Map<String, String>? headers;
    Map<String, dynamic>? body;
    final client = DeepSeekScriptClient(
      post: (uri, sentHeaders, sentBody, token) async {
        endpoint = uri;
        headers = sentHeaders;
        body = jsonDecode(sentBody) as Map<String, dynamic>;
        return (status: 200, body: jsonEncode(_reply()));
      },
    );
    final reply = await client.write(
      model: 'deepseek-flash',
      apiKey: 'sk-test-session-only',
      messages: const [
        DeepSeekMessage(role: 'user', content: '输入 hello'),
      ],
    );
    expect(endpoint.toString(), deepSeekEndpoint);
    expect(headers!['Authorization'], 'Bearer sk-test-session-only');
    expect(jsonEncode(body), isNot(contains('sk-test-session-only')));
    expect(jsonEncode(body), contains('输入 hello'));
    expect(body!['model'], 'deepseek-flash');
    expect(body!['thinking'], {'type': 'disabled'});
    expect(body!['max_tokens'], greaterThanOrEqualTo(2048));
    expect(extractScriptFromReply(reply), 'STRING hello');
  });

  test('rejects every non-stop finish reason and a missing one', () async {
    for (final reason in [
      'length',
      'content_filter',
      'tool_calls',
      'insufficient_system_resource',
      'aborted',
      null,
    ]) {
      final client = DeepSeekScriptClient(
        post: (_, __, ___, ____) async =>
            (status: 200, body: jsonEncode(_reply(finishReason: reason))),
      );
      await expectLater(
        client.write(
          model: 'deepseek-flash',
          apiKey: 'sk-test',
          messages: const [DeepSeekMessage(role: 'user', content: 'x')],
        ),
        throwsFormatException,
      );
    }
  });

  test('never leaks the key or response body in an HTTP error', () async {
    final client = DeepSeekScriptClient(
      post: (_, __, ___, ____) async =>
          (status: 401, body: '{"error":"bad key sk-test-session-only"}'),
    );
    await expectLater(
      client.write(
        model: 'deepseek-flash',
        apiKey: 'sk-test-session-only',
        messages: const [DeepSeekMessage(role: 'user', content: 'x')],
      ),
      throwsA(
        isA<StateError>().having(
          (error) => error.message,
          'message',
          allOf(isNot(contains('sk-test')), contains('401')),
        ),
      ),
    );
  });

  test('rejects an invalid model or empty key before any request', () async {
    var calls = 0;
    final client = DeepSeekScriptClient(
      post: (_, __, ___, ____) async {
        calls++;
        return (status: 200, body: '{}');
      },
    );
    for (final model in ['deepseek-chat', '../model', 'deepseek-unknown']) {
      await expectLater(
        client.write(
          model: model,
          apiKey: 'sk-test',
          messages: const [DeepSeekMessage(role: 'user', content: 'x')],
        ),
        throwsFormatException,
      );
    }
    await expectLater(
      client.write(
        model: 'deepseek-flash',
        apiKey: '',
        messages: const [DeepSeekMessage(role: 'user', content: 'x')],
      ),
      throwsFormatException,
    );
    expect(calls, 0);
  });

  test('normalizes API keys for saving under the request rules', () {
    expect(normalizeDeepSeekApiKey(' sk-fake '), 'sk-fake');
    for (final key in ['', 'x' * 257, 'a\nb', 'a\rb']) {
      expect(() => normalizeDeepSeekApiKey(key), throwsFormatException);
    }
  });

  test('extracts only the first fenced script and keeps protocol limits', () {
    expect(
      extractScriptFromReply('说明\n```usbscript\nDELAY 3000\nENTER\n```\n更多'),
      'DELAY 3000\nENTER',
    );
    final prompt = buildScriptSystemPrompt(currentScript: 'STRING current');
    expect(prompt, contains('512 bytes'));
    expect(prompt, contains('128 actions'));
    expect(prompt, contains('30 seconds'));
    expect(prompt, contains('STRING current'));
    expect(prompt, contains('Never claim'));
    expect(prompt, contains('用用户的语言自然交流'));
    expect(prompt, contains('解释或讨论时正常回答，不替换草稿'));
    expect(prompt, contains('只有用户明确要求修改时，保留无关内容'));
    expect(prompt, contains('恰好一个包含完整草稿的 ```usbscript'));
    expect(prompt, contains('允许普通 GUI 应用启动'));
    expect(prompt, contains('不要提供终端攻击载荷'));
    expect(prompt, contains('不支持鼠标'));
    expect(prompt, contains('128 bytes per line'));
    expect(prompt, contains('DELAY <0..30000>'));
    expect(
        prompt,
        contains(
            'ENTER TAB ESC BACKSPACE SPACE UP DOWN LEFT RIGHT DELETE HOME END'));
    expect(prompt, contains('CTRL|ALT|SHIFT|GUI'));
    expect(prompt, contains('standalone GUI (physical Windows/Win key) is unsupported'));
    expect(prompt, contains('CTRL ESC can open Start'));
    expect(prompt, contains('not the same key'));
    expect(prompt, contains('insists on the physical'));
    expect(prompt, contains('GUI r opens Run, not Start'));
    expect(prompt, contains('This sandbox is only for text review.'));
    expect(prompt, isNot(contains('inert, benign keyboard demonstrations')));
    expect(buildScriptSystemPrompt(),
        contains('The sandbox draft is currently empty.'));
  });

  test('only one explicitly marked block is a proposal', () {
    expect(extractScriptProposal('Just an explanation.'), isNull);
    expect(extractScriptProposal('```\nENTER\n```'), isNull);
    expect(extractScriptProposal('```usbscript\nENTER\n```'), 'ENTER');
    expect(
        extractScriptProposal(
            '```usbscript\nENTER\n```\n```usbscript\nTAB\n```'),
        isNull);
  });

  test('proposal fences must be complete standalone top-level blocks', () {
    for (final reply in [
      '示例：\n````text\n```usbscript\nENTER\n```\n````',
      '> ```usbscript\n> ENTER\n> ```',
      '- ```usbscript\n  ENTER\n  ```',
      '  ```usbscript\n  ENTER\n  ```',
      'before ```usbscript\nENTER\n```',
      '```usbscript\nENTER',
      '```usbscript\nENTER\n````',
      '```usbscript\n```\n',
      '```usbscript\nENTER\n```\n```usbscript\nTAB',
      '```usbscript\nENTER\n```\n```usbscript\nTAB\n```',
    ]) {
      expect(extractScriptProposal(reply), isNull, reason: reply);
    }
    const response = '说明\r\n```usbscript\r\nENTER\r\n```\r\n结束';
    final proposal = findScriptProposal(response)!;
    expect(proposal.script, 'ENTER');
    expect(response.replaceRange(proposal.start, proposal.end, '').trim(),
        '说明\r\n\r\n结束');
    expect(scriptProposalExplanation(response, proposal), '说明\n\n结束');
    const spaced = '第一段\n\n保留段落\n\n\n```usbscript\nENTER\n```\n\n\n结尾';
    expect(scriptProposalExplanation(spaced, findScriptProposal(spaced)!),
        '第一段\n\n保留段落\n\n结尾');
  });

  test('cancelling closes the in-flight HTTP request', () async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    var closed = false;
    server.listen((request) async {
      await request.drain<void>();
      request.response.headers.contentType = ContentType.json;
      await request.response.flush();
      await Future<void>.delayed(const Duration(seconds: 5));
      closed = true;
      await request.response.close();
    });
    final client = DeepSeekScriptClient(
      endpoint: Uri.parse('http://127.0.0.1:${server.port}/chat/completions'),
    );
    final token = DeepSeekCancelToken();
    final pending = client.write(
      model: 'deepseek-flash',
      apiKey: 'sk-test',
      messages: const [DeepSeekMessage(role: 'user', content: 'x')],
      cancelToken: token,
    );
    await Future<void>.delayed(const Duration(milliseconds: 50));
    token.cancel();
    await expectLater(pending, throwsFormatException);
    await Future<void>.delayed(const Duration(milliseconds: 50));
    expect(closed, isFalse);
  });
}
