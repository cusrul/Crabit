import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:crabit_watch_app/presentation/pages/home/workshop_opencode_navigation.dart';
import 'package:crabit_watch_app/presentation/pages/home/workshop_opencode_pane.dart';

void main() {
  group('WorkshopOpenCodeOriginPolicy.tryCreateForBackend', () {
    final backend = Uri.parse('http://192.168.1.20:8770/');

    test('accepts only the configured backend origin', () {
      final policy = WorkshopOpenCodeOriginPolicy.tryCreateForBackend(
        Uri.parse('http://192.168.1.20:8770/auth/connect/abc?x=1'),
        backend,
      );

      expect(policy, isNotNull);
      expect(policy!.originLabel, 'http://192.168.1.20:8770');
      expect(policy.allows(Uri.parse('http://192.168.1.20:8770/')), isTrue);
      expect(
        policy.allows(Uri.parse('http://192.168.1.20:8770/session/1')),
        isTrue,
      );
    });

    test('rejects another host, port, scheme, user-info, or loopback', () {
      WorkshopOpenCodeOriginPolicy? create(String url) =>
          WorkshopOpenCodeOriginPolicy.tryCreateForBackend(
            Uri.parse(url),
            backend,
          );

      expect(create('http://192.168.1.21:8770/'), isNull);
      expect(create('http://192.168.1.20:8771/'), isNull);
      expect(create('https://192.168.1.20:8770/'), isNull);
      expect(create('http://user:pass@192.168.1.20:8770/'), isNull);
      expect(create('http://127.0.0.1:8770/'), isNull);
      expect(create('https://example.com/'), isNull);
      expect(create('file:///secret'), isNull);
    });

    test('rejects an invalid configured backend as well', () {
      expect(
        WorkshopOpenCodeOriginPolicy.tryCreateForBackend(
          Uri.parse('http://192.168.1.20:8770/'),
          Uri.parse('ftp://192.168.1.20:8770'),
        ),
        isNull,
      );
    });

    test('the loopback-only factory still rejects a LAN backend', () {
      expect(
        WorkshopOpenCodeOriginPolicy.tryCreate(
          Uri.parse('http://192.168.1.20:8770/'),
        ),
        isNull,
      );
    });
  });

  testWidgets('an allowed backend origin reaches the supplied host builder', (
    tester,
  ) async {
    WorkshopOpenCodeOriginPolicy? seen;

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: WorkshopOpenCodePane(
            url: Uri.parse('http://192.168.1.20:8770/auth/connect/abc'),
            backendOrigin: Uri.parse('http://192.168.1.20:8770/'),
            debugWebViewBuilder: (context, url, policy, onBlocked) {
              seen = policy;
              return const Text('MOBILE-WEBVIEW');
            },
          ),
        ),
      ),
    );

    expect(find.text('MOBILE-WEBVIEW'), findsOneWidget);
    expect(seen?.originLabel, 'http://192.168.1.20:8770');
  });

  testWidgets('an off-origin pairing URL is rejected without leaking it', (
    tester,
  ) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: WorkshopOpenCodePane(
            url: Uri.parse('https://evil.example/?token=super-secret'),
            backendOrigin: Uri.parse('http://192.168.1.20:8770/'),
          ),
        ),
      ),
    );

    expect(find.textContaining('已配置后端 origin'), findsOneWidget);
    expect(find.textContaining('super-secret'), findsNothing);
  });
}
