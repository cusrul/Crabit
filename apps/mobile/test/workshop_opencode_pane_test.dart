import 'package:crabit_watch_app/presentation/pages/home/workshop_opencode_navigation.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_opencode_pane.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  group('WorkshopOpenCodeOriginPolicy', () {
    test('accepts an exact loopback origin and same-origin URLs', () {
      final policy = WorkshopOpenCodeOriginPolicy.tryCreate(
        Uri.parse('http://127.0.0.1:4096/?token=pairing-token'),
      );

      expect(policy, isNotNull);
      expect(policy!.originLabel, 'http://127.0.0.1:4096');
      expect(policy.allows(Uri.parse('http://127.0.0.1:4096/')), isTrue);
      expect(
        policy.allows(Uri.parse('http://127.0.0.1:4096/session/abc?x=1#part')),
        isTrue,
      );
      expect(policy.allowsUrl('http://127.0.0.1:4096/new'), isTrue);
    });

    test('rejects a different host, port, scheme, or user-info', () {
      final policy = WorkshopOpenCodeOriginPolicy.tryCreate(
        Uri.parse('http://127.0.0.1:4096/'),
      )!;

      expect(policy.allows(Uri.parse('http://localhost:4096/')), isFalse);
      expect(policy.allows(Uri.parse('http://127.0.0.1:4097/')), isFalse);
      expect(policy.allows(Uri.parse('https://127.0.0.1:4096/')), isFalse);
      expect(policy.allows(Uri.parse('http://user:pass@127.0.0.1:4096/')),
          isFalse);
      expect(policy.allows(Uri.parse('https://example.com/')), isFalse);
      expect(policy.allows(Uri.parse('file:///C:/secret')), isFalse);
      expect(policy.allows(Uri.parse('about:blank')), isFalse);
      expect(policy.allows(null), isFalse);
    });

    test('supports IPv6 loopback', () {
      final policy = WorkshopOpenCodeOriginPolicy.tryCreate(
        Uri.parse('https://[::1]:8443/'),
      );

      expect(policy, isNotNull);
      expect(policy!.originLabel, 'https://[::1]:8443');
      expect(policy.allows(Uri.parse('https://[::1]:8443/app')), isTrue);
      expect(policy.allows(Uri.parse('http://[::1]:8443/app')), isFalse);
      expect(policy.allows(Uri.parse('https://[::2]:8443/app')), isFalse);
    });

    test('rejects non-loopback and unsafe initial URLs', () {
      expect(
        WorkshopOpenCodeOriginPolicy.tryCreate(
          Uri.parse('https://example.com/'),
        ),
        isNull,
      );
      expect(
        WorkshopOpenCodeOriginPolicy.tryCreate(
          Uri.parse('http://127.0.0.1.example.com:4096/'),
        ),
        isNull,
      );
      expect(
        WorkshopOpenCodeOriginPolicy.tryCreate(
          Uri.parse('ftp://127.0.0.1:4096/'),
        ),
        isNull,
      );
      expect(
        WorkshopOpenCodeOriginPolicy.tryCreate(
          Uri.parse('http://user:pass@127.0.0.1:4096/'),
        ),
        isNull,
      );
      expect(
        WorkshopOpenCodeOriginPolicy.tryCreate(
          Uri.parse('http://127.0.0.1:0/'),
        ),
        isNull,
      );
    });
  });

  group('navigation decisions', () {
    test('hands only external HTTPS links to the system browser', () {
      final policy = WorkshopOpenCodeOriginPolicy.tryCreate(
        Uri.parse('http://127.0.0.1:4096/'),
      )!;
      final opened = <Uri>[];
      final blocked = <Uri>[];
      WorkshopOpenCodeNavigationDecision decide(String url) =>
          decideWorkshopOpenCodeNavigation(
            policy,
            url,
            onExternal: opened.add,
            onBlocked: blocked.add,
          );

      const login = 'https://auth.example.com/authorize?state=abc#continue';
      expect(decide(login), WorkshopOpenCodeNavigationDecision.external);
      expect(decide('http://127.0.0.1:4096/session'),
          WorkshopOpenCodeNavigationDecision.allow);
      for (final url in [
        'http://auth.example.com/',
        'https://user:pass@auth.example.com/',
        'file:///C:/Windows/',
        'custom-app://open/',
      ]) {
        expect(decide(url), WorkshopOpenCodeNavigationDecision.block);
      }
      expect(opened, [Uri.parse(login)]);
      expect(blocked, hasLength(4));
    });

    test('allows same-origin and blocks external redirects', () {
      final policy = WorkshopOpenCodeOriginPolicy.tryCreate(
        Uri.parse('http://127.0.0.1:4096/'),
      )!;
      Uri? blocked;

      expect(
        decideWorkshopOpenCodeNavigation(
          policy,
          'http://127.0.0.1:4096/session',
        ),
        WorkshopOpenCodeNavigationDecision.allow,
      );
      expect(blocked, isNull);

      expect(
        decideWorkshopOpenCodeNavigation(
          policy,
          'https://example.com/?token=secret',
          onBlocked: (uri) => blocked = uri,
        ),
        WorkshopOpenCodeNavigationDecision.block,
      );
      expect(blocked, isNotNull);
      expect(blocked!.host, 'example.com');
    });

    test('does not report a blocked callback for unparseable URLs', () {
      final policy = WorkshopOpenCodeOriginPolicy.tryCreate(
        Uri.parse('http://127.0.0.1:4096/'),
      )!;
      var called = false;

      expect(
        decideWorkshopOpenCodeNavigation(
          policy,
          'http://[',
          onBlocked: (_) => called = true,
        ),
        WorkshopOpenCodeNavigationDecision.block,
      );
      expect(called, isFalse);
    });
  });

  test('safe origin labels never expose path, query, fragment, or user-info',
      () {
    expect(
      workshopOpenCodeSafeOriginLabel(
        Uri.parse('https://example.com/private?token=secret#frag'),
      ),
      'https://example.com:443',
    );
    expect(
      workshopOpenCodeSafeOriginLabel(
        Uri.parse('http://user:pass@127.0.0.1:4096/private'),
      ),
      'http://127.0.0.1:4096',
    );
    expect(
      workshopOpenCodeSafeOriginLabel(Uri.parse('not a uri')),
      '无效地址',
    );
    expect(
      workshopOpenCodeSafeOriginUri(
        Uri.parse('https://example.com/private?token=secret#frag'),
      ),
      Uri.parse('https://example.com:443'),
    );
  });

  testWidgets('invalid URLs show loopback guidance without leaking the token', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: WorkshopOpenCodePane(
            url: Uri.parse('https://example.com/?token=super-secret'),
          ),
        ),
      ),
    );

    expect(find.textContaining('loopback'), findsOneWidget);
    expect(find.textContaining('https://example.com:443'), findsOneWidget);
    expect(find.textContaining('super-secret'), findsNothing);
  });

  testWidgets('valid loopback URL reaches the supplied host builder', (
    tester,
  ) async {
    Uri? seenUrl;
    WorkshopOpenCodeOriginPolicy? seenPolicy;

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: WorkshopOpenCodePane(
            url: Uri.parse('http://127.0.0.1:4096/session?token=pairing'),
            debugWebViewBuilder: (context, url, policy, onBlocked) {
              seenUrl = url;
              seenPolicy = policy;
              return const Text('WEBVIEW');
            },
          ),
        ),
      ),
    );

    expect(find.text('WEBVIEW'), findsOneWidget);
    expect(seenUrl, Uri.parse('http://127.0.0.1:4096/session?token=pairing'));
    expect(seenPolicy?.originLabel, 'http://127.0.0.1:4096');
  });

  testWidgets('blocked navigation shows a safe banner and notifies the caller',
      (
    tester,
  ) async {
    Uri? reported;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: WorkshopOpenCodePane(
            url: Uri.parse('http://127.0.0.1:4096/'),
            onNavigationBlocked: (uri) => reported = uri,
            debugWebViewBuilder: (context, url, policy, onBlocked) {
              return TextButton(
                onPressed: () => onBlocked(
                  Uri.parse('https://evil.example/?token=super-secret'),
                ),
                child: const Text('SIMULATE'),
              );
            },
          ),
        ),
      ),
    );

    await tester.tap(find.text('SIMULATE'));
    await tester.pump();

    expect(reported, isNotNull);
    expect(reported!.host, 'evil.example');
    expect(reported!.hasQuery, isFalse);
    expect(reported!.hasFragment, isFalse);
    expect(find.textContaining('https://evil.example:443'), findsOneWidget);
    expect(find.textContaining('super-secret'), findsNothing);

    await tester.tap(find.byTooltip('关闭'));
    await tester.pump();
    expect(find.textContaining('已阻止跳转'), findsNothing);
  });
}
