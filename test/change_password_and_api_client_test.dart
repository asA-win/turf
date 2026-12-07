import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/services/realtime_service.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/features/auth/presentation/screens/account_security_screen.dart';

class _InMemorySecureStore implements SecureTokenStore {
  final Map<String, String> _data = {};

  @override
  Future<void> delete(String key) async => _data.remove(key);

  @override
  Future<String?> read(String key) async => _data[key];

  @override
  Future<void> write(String key, String value) async => _data[key] = value;
}

class _CapturingAdapter implements HttpClientAdapter {
  final List<RequestOptions> requests = [];
  final Map<String, dynamic> Function(RequestOptions options) handler;

  _CapturingAdapter(this.handler);

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    requests.add(options);
    final res = handler(options);
    return ResponseBody.fromString(
      jsonEncode(res['body'] ?? {}),
      res['status'] as int? ?? 200,
      headers: {
        Headers.contentTypeHeader: [Headers.jsonContentType],
      },
    );
  }

  @override
  void close({bool force = false}) {}
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUpAll(() {
    GoogleFonts.config.allowRuntimeFetching = false;
  });

  setUp(() async {
    SharedPreferences.setMockInitialValues({});
    SessionManager.setSecureStoreForTesting(_InMemorySecureStore());
    SessionManager.resetInMemoryForTesting();
    await SessionManager.saveSession(
      token: 'initial-jwt-token',
      email: 'player@test.com',
    );
  });

  test('dioClientProvider attaches Authorization header on /auth/change-password but not on /auth/login', () async {
    final adapter = _CapturingAdapter((_) => {'status': 200, 'body': {'ok': true}});
    final container = ProviderContainer();
    addTearDown(container.dispose);

    final dio = container.read(dioClientProvider);
    dio.httpClientAdapter = adapter;

    await dio.post('/auth/login', data: {'email': 'a@b.com', 'password': 'pw'});
    await dio.post('/auth/change-password', data: {
      'old_password': 'OldPassword@1',
      'new_password': 'NewPassword@1',
    });

    expect(adapter.requests[0].headers['Authorization'], isNull);
    expect(adapter.requests[1].headers['Authorization'], equals('Bearer initial-jwt-token'));
  });

  testWidgets('AccountSecurityScreen sends auth header, surfaces inline errors, and stores rotated token', (tester) async {
    final adapter = _CapturingAdapter((options) {
      final data = options.data as Map<String, dynamic>;
      if (data['old_password'] == 'WrongPass') {
        return {
          'status': 400,
          'body': {'detail': 'Incorrect current password'},
        };
      }
      return {
        'status': 200,
        'body': {
          'success': true,
          'message': 'Password updated successfully',
          'access_token': 'rotated-jwt-token',
        },
      };
    });

    final container = ProviderContainer(
      overrides: [
        realtimeServiceProvider.overrideWith((ref) {
          final svc = RealtimeService(tokenProvider: ({bool forceRefresh = false}) async => null);
          ref.onDispose(() => svc.dispose());
          return svc;
        }),
      ],
    );
    addTearDown(container.dispose);

    final dio = container.read(dioClientProvider);
    dio.httpClientAdapter = adapter;

    final overrideContainer = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(dio),
        realtimeServiceProvider.overrideWith((ref) {
          final svc = RealtimeService(tokenProvider: ({bool forceRefresh = false}) async => null);
          ref.onDispose(() => svc.dispose());
          return svc;
        }),
      ],
    );
    addTearDown(overrideContainer.dispose);

    await tester.pumpWidget(
      UncontrolledProviderScope(
        container: overrideContainer,
        child: const MaterialApp(home: AccountSecurityScreen()),
      ),
    );
    await tester.pumpAndSettle();

    // Open Change Password modal
    await tester.ensureVisible(find.text('Change Password'));
    await tester.tap(find.text('Change Password'));
    await tester.pumpAndSettle();

    // Submit wrong current password -> shows inline error inside modal
    final fields = find.byType(TextFormField);
    await tester.enterText(fields.at(0), 'WrongPass');
    await tester.enterText(fields.at(1), 'NewPassword@123');
    await tester.tap(find.text('Update Password'));
    await tester.pumpAndSettle();

    expect(find.text('Incorrect current password'), findsOneWidget);
    expect(adapter.requests.last.headers['Authorization'], equals('Bearer initial-jwt-token'));

    // Submit valid password -> updates token and closes modal
    await tester.enterText(fields.at(0), 'OldPassword@123');
    await tester.tap(find.text('Update Password'));
    await tester.pumpAndSettle();

    expect(find.text('Password changed successfully!'), findsOneWidget);
    expect(await SessionManager.getToken(), equals('rotated-jwt-token'));
  });
}
