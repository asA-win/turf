import 'dart:convert';

import 'package:dio/dio.dart';
import 'package:firebase_auth/firebase_auth.dart' as firebase_auth;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:fpdart/fpdart.dart';
import 'package:go_router/go_router.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:turf_app/core/constants/api_constants.dart';
import 'package:turf_app/core/error/failure.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/providers/firebase_providers.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/features/auth/domain/repositories/auth_repository.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_controller.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_providers.dart';
import 'package:turf_app/features/auth/presentation/screens/login_screen.dart';

class _StubHttpAdapter implements HttpClientAdapter {
  final List<String> pathsCalled = [];
  final Map<String, dynamic> Function(RequestOptions options) handler;

  _StubHttpAdapter(this.handler);

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    pathsCalled.add('${options.method} ${options.path}');
    final res = handler(options);
    if (res['dioError'] is DioExceptionType) {
      throw DioException(
        requestOptions: options,
        type: res['dioError'] as DioExceptionType,
        message: 'Simulated network error',
      );
    }
    final status = res['status'] as int? ?? 200;
    return ResponseBody.fromString(
      jsonEncode(res['body'] ?? {}),
      status,
      headers: {
        Headers.contentTypeHeader: [Headers.jsonContentType],
      },
    );
  }

  @override
  void close({bool force = false}) {}
}

class _InMemorySecureStore implements SecureTokenStore {
  final Map<String, String> values = {};

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String value) async {
    values[key] = value;
  }

  @override
  Future<void> delete(String key) async {
    values.remove(key);
  }
}

class _FakeAuthRepository extends Fake implements AuthRepository {
  final Either<Failure, firebase_auth.UserCredential> Function()? onSignInWithGoogle;
  int loginWithEmailCalls = 0;

  _FakeAuthRepository({this.onSignInWithGoogle});

  @override
  Stream<firebase_auth.User?> get authStateChanges => const Stream.empty();

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> loginWithEmail(
    String email,
    String password,
  ) async {
    loginWithEmailCalls++;
    return left(AuthFailure('not mocked'));
  }

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> signInWithGoogle() async {
    if (onSignInWithGoogle != null) {
      return onSignInWithGoogle!();
    }
    return left(AuthFailure('Google sign-in cancelled'));
  }

  @override
  Future<Either<Failure, void>> signOut() async => right(null);
}

Dio _buildDio(_StubHttpAdapter adapter) {
  final dio = Dio(
    BaseOptions(
      baseUrl: 'http://test.local/api/v1',
      connectTimeout: const Duration(milliseconds: ApiConstants.connectTimeout),
      receiveTimeout: const Duration(milliseconds: ApiConstants.receiveTimeout),
    ),
  );
  dio.httpClientAdapter = adapter;
  return dio;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUpAll(() {
    GoogleFonts.config.allowRuntimeFetching = false;
  });

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    SessionManager.setSecureStoreForTesting(_InMemorySecureStore());
    SessionManager.resetInMemoryForTesting();
  });

  tearDown(() {
    SessionManager.setSecureStoreForTesting(null);
    SessionManager.resetInMemoryForTesting();
  });

  test('dioClientProvider uses 30s timeouts aligned with ApiConstants', () {
    final container = ProviderContainer();
    addTearDown(container.dispose);

    final dio = container.read(dioClientProvider);
    expect(dio.options.connectTimeout, const Duration(milliseconds: 30000));
    expect(dio.options.receiveTimeout, const Duration(milliseconds: 30000));
  });

  test('googleSignInProvider initializes cleanly', () {
    final container = ProviderContainer();
    addTearDown(container.dispose);

    expect(() => container.read(googleSignInProvider), returnsNormally);
  });

  test('AuthController.login surfaces server/network timeout instead of Invalid email or password', () async {
    final adapter = _StubHttpAdapter((options) {
      return {'dioError': DioExceptionType.connectionTimeout};
    });
    final fakeRepo = _FakeAuthRepository();

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(adapter)),
        authRepositoryProvider.overrideWithValue(fakeRepo),
      ],
    );
    addTearDown(container.dispose);
    container.listen(authControllerProvider, (_, __) {});

    final role = await container
        .read(authControllerProvider.notifier)
        .login('player@example.com', 'Secret123');

    expect(role, isNull);
    expect(fakeRepo.loginWithEmailCalls, 0);
    final state = container.read(authControllerProvider);
    expect(state.hasError, isTrue);
    expect(state.error.toString(), contains('Unable to reach server'));
    expect(state.error.toString().toLowerCase(), isNot(contains('invalid email or password')));
  });

  testWidgets('Customer LoginScreen validates, edits email/password normally, toggles visibility, and logs in', (tester) async {
    final adapter = _StubHttpAdapter((options) {
      if (options.method == 'POST' && options.path == '/auth/login') {
        return {
          'status': 200,
          'body': {
            'access_token': 'cust-jwt-123',
            'user': {
              'id': 7,
              'firebase_uid': 'usr_cust_7',
              'email': 'player.one@example.com',
              'full_name': 'Player One',
              'role': 'user',
              'owner_status': 'approved',
            },
          },
        };
      }
      if (options.method == 'GET' && options.path == '/users/me') {
        return {
          'status': 200,
          'body': {
            'id': 7,
            'firebase_uid': 'usr_cust_7',
            'email': 'player.one@example.com',
            'full_name': 'Player One',
            'role': 'user',
            'owner_status': 'approved',
          },
        };
      }
      return {'status': 404, 'body': {}};
    });
    final fakeRepo = _FakeAuthRepository();

    final router = GoRouter(
      initialLocation: '/login',
      routes: [
        GoRoute(path: '/login', builder: (_, __) => const LoginScreen()),
        GoRoute(path: '/home', builder: (_, __) => const Scaffold(body: Text('HOME_SCREEN'))),
        GoRoute(path: '/signup', builder: (_, __) => const Scaffold(body: Text('SIGNUP_SCREEN'))),
      ],
    );

    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          dioClientProvider.overrideWithValue(_buildDio(adapter)),
          authRepositoryProvider.overrideWithValue(fakeRepo),
        ],
        child: MaterialApp.router(routerConfig: router),
      ),
    );
    await tester.pumpAndSettle();

    // Switch to Email & Password tab
    await tester.tap(find.text('Email & Password'));
    await tester.pumpAndSettle();

    final emailFieldFinder = find.byWidgetPredicate(
      (w) => w is TextField && w.decoration?.hintText == 'user@example.com',
    );
    final passwordFieldFinder = find.byWidgetPredicate(
      (w) => w is TextField && w.decoration?.hintText == 'Enter password',
    );

    final emailField = tester.widget<TextField>(emailFieldFinder);
    expect(emailField.autocorrect, isFalse);
    expect(emailField.enableSuggestions, isFalse);
    expect(emailField.enableInteractiveSelection, isTrue);

    // Invalid email stops before API call
    await tester.enterText(emailFieldFinder, 'invalidemail');
    await tester.tap(find.text('Login with Email'));
    await tester.pumpAndSettle();
    expect(find.text('Please enter a valid email address'), findsOneWidget);
    expect(adapter.pathsCalled, isEmpty);

    // Cursor placement + single character backspace + middle edit (no auto select-all)
    await tester.enterText(emailFieldFinder, 'playxr.one@example.com');
    await tester.pump();
    final emailCtrl = emailField.controller!;
    emailCtrl.selection = const TextSelection.collapsed(offset: 5); // right after 'playx'
    await tester.pump();

    await tester.sendKeyEvent(LogicalKeyboardKey.backspace);
    await tester.pump();
    expect(emailCtrl.text, 'playr.one@example.com');
    expect(emailCtrl.selection.isCollapsed, isTrue);
    expect(emailCtrl.selection.baseOffset, 4);

    // Insert 'e' at offset 4 to spell 'player.one@example.com'
    emailCtrl.value = const TextEditingValue(
      text: 'player.one@example.com',
      selection: TextSelection.collapsed(offset: 5),
    );
    await tester.pump();
    expect(emailCtrl.text, 'player.one@example.com');

    // Explicit select-all works when requested
    final editableState = tester.state<EditableTextState>(
      find.descendant(of: emailFieldFinder, matching: find.byType(EditableText)),
    );
    editableState.selectAll(SelectionChangedCause.keyboard);
    await tester.pump();
    expect(emailCtrl.selection.start, 0);
    expect(emailCtrl.selection.end, 'player.one@example.com'.length);

    // Password visibility toggle works
    expect(tester.widget<TextField>(passwordFieldFinder).obscureText, isTrue);
    await tester.tap(find.byIcon(Icons.visibility_off_outlined));
    await tester.pump();
    expect(tester.widget<TextField>(passwordFieldFinder).obscureText, isFalse);

    await tester.enterText(passwordFieldFinder, 'StrongPass123');
    await tester.tap(find.text('Login with Email'));
    await tester.pumpAndSettle();

    expect(find.text('HOME_SCREEN'), findsOneWidget);
    expect(adapter.pathsCalled, contains('POST /auth/login'));
    expect(adapter.pathsCalled, contains('GET /users/me'));
  });

  testWidgets('Customer LoginScreen shows SHA-1 dialog on Google ApiException 10 and ignores cancellation', (tester) async {
    var shouldCancel = true;
    final fakeRepo = _FakeAuthRepository(
      onSignInWithGoogle: () {
        if (shouldCancel) {
          return left(AuthFailure('Google sign-in cancelled'));
        }
        return left(AuthFailure('PlatformException(sign_in_failed, ApiException: 10, null, null)'));
      },
    );

    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          authRepositoryProvider.overrideWithValue(fakeRepo),
        ],
        child: const MaterialApp(home: LoginScreen()),
      ),
    );
    await tester.pumpAndSettle();

    await tester.ensureVisible(find.text('Google'));
    await tester.tap(find.text('Google'));
    await tester.pumpAndSettle();
    expect(find.text('Google Sign-In Note'), findsNothing);

    shouldCancel = false;
    await tester.tap(find.text('Google'));
    await tester.pumpAndSettle();
    expect(find.text('Google Sign-In Note'), findsOneWidget);
  });
}
