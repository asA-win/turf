import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:firebase_auth/firebase_auth.dart' as firebase_auth;
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:fpdart/fpdart.dart';
import 'package:go_router/go_router.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:turf_app/core/error/failure.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/features/auth/domain/repositories/auth_repository.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_controller.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_providers.dart';
import 'package:turf_app/features/auth/presentation/controllers/user_provider.dart';
import 'package:turf_app/features/auth/presentation/screens/login_screen.dart';

class _FakeFirebaseUser extends Fake implements firebase_auth.User {
  @override
  final String uid;
  @override
  final String? email;
  @override
  final String? displayName;
  @override
  final String? phoneNumber;
  final String? _idToken;

  _FakeFirebaseUser({
    required this.uid,
    this.email,
    this.displayName,
    String? idToken = 'fake-firebase-id-token',
  })  : phoneNumber = null,
        _idToken = idToken;

  @override
  Future<String?> getIdToken([bool forceRefresh = false]) async => _idToken;
}

class _FakeUserCredential extends Fake implements firebase_auth.UserCredential {
  @override
  final firebase_auth.User? user;

  _FakeUserCredential(this.user);
}

class _FakeAuthRepository implements AuthRepository {
  final Either<Failure, firebase_auth.UserCredential> Function()? onLoginWithEmail;
  final Either<Failure, firebase_auth.UserCredential> Function()? onSignInWithGoogle;
  int signOutCalls = 0;

  _FakeAuthRepository({this.onLoginWithEmail, this.onSignInWithGoogle});

  @override
  Stream<firebase_auth.User?> get authStateChanges => const Stream.empty();

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> loginWithEmail(
    String email,
    String password,
  ) async {
    if (onLoginWithEmail != null) {
      return onLoginWithEmail!();
    }
    return left(AuthFailure('not mocked'));
  }

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> loginWithPhone(
    String phoneNumber,
    String password,
  ) async {
    return left(AuthFailure('not mocked'));
  }

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> signUpWithEmail(
    String email,
    String password,
    String username,
    String contact,
  ) async {
    return left(AuthFailure('not mocked'));
  }

  @override
  Future<Either<Failure, void>> signOut() async {
    signOutCalls++;
    return right(null);
  }

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> signInWithGoogle() async {
    if (onSignInWithGoogle != null) {
      return onSignInWithGoogle!();
    }
    return left(AuthFailure('not mocked'));
  }

  @override
  Future<void> sendPhoneOtp({
    required String phoneNumber,
    required Function(String verificationId, int? resendToken) onCodeSent,
    required Function(firebase_auth.FirebaseAuthException error) onVerificationFailed,
    required Function(firebase_auth.PhoneAuthCredential credential) onVerificationCompleted,
    required Function(String verificationId) onCodeAutoRetrievalTimeout,
    int? resendToken,
  }) async {}

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> verifyPhoneOtp({
    required String verificationId,
    required String smsCode,
  }) async {
    return left(AuthFailure('not mocked'));
  }

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> signInWithPhoneCredential(
    firebase_auth.PhoneAuthCredential credential,
  ) async {
    return left(AuthFailure('not mocked'));
  }
}

class _RecordedRequest {
  final String method;
  final String path;
  final Map<String, dynamic> headers;

  _RecordedRequest(this.method, this.path, this.headers);
}

class _MockAdapter implements HttpClientAdapter {
  final List<_RecordedRequest> requests = [];
  final Map<String, dynamic> Function(RequestOptions options) handler;

  _MockAdapter(this.handler);

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    requests.add(
      _RecordedRequest(options.method, options.path, Map<String, dynamic>.from(options.headers)),
    );
    final res = handler(options);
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

Dio _buildDio(_MockAdapter adapter) {
  final dio = Dio(BaseOptions(baseUrl: 'http://test.local/api/v1'));
  dio.httpClientAdapter = adapter;
  return dio;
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

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    SessionManager.setSecureStoreForTesting(_InMemorySecureStore());
    SessionManager.resetInMemoryForTesting();
  });

  tearDown(() {
    SessionManager.setSecureStoreForTesting(null);
    SessionManager.resetInMemoryForTesting();
  });

  test('AuthController.login Tier 2 attaches Firebase ID token to POST /users/ and returns synced role', () async {
    final adapter = _MockAdapter((options) {
      if (options.path == '/auth/login') {
        return {'status': 401, 'body': {'detail': 'Invalid email or password'}};
      }
      if (options.method == 'GET' && options.path == '/users/me') {
        return {'status': 404, 'body': {'detail': 'User not found'}};
      }
      if (options.method == 'POST' && options.path == '/users/') {
        return {
          'status': 200,
          'body': {
            'id': 42,
            'firebase_uid': 'fb_uid_sync',
            'email': 'fbplayer@example.com',
            'full_name': 'FB Player',
            'role': 'user',
          },
        };
      }
      return {'status': 500, 'body': {}};
    });
    final fakeRepo = _FakeAuthRepository(
      onLoginWithEmail: () => right(
        _FakeUserCredential(
          _FakeFirebaseUser(
            uid: 'fb_uid_sync',
            email: 'fbplayer@example.com',
            displayName: 'FB Player',
            idToken: 'real-fb-id-token-123',
          ),
        ),
      ),
    );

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
        .login('fbplayer@example.com', 'FirebasePass!123');

    expect(role, equals('user'));
    expect(container.read(authControllerProvider).hasError, isFalse);

    final createUserReq = adapter.requests.firstWhere(
      (r) => r.method == 'POST' && r.path == '/users/',
    );
    expect(createUserReq.headers['Authorization'], equals('Bearer real-fb-id-token-123'));
  });

  test('AuthController.login Tier 2 returns null and surfaces 403 email verification message when sync fails', () async {
    final adapter = _MockAdapter((options) {
      if (options.path == '/auth/login') {
        return {'status': 401, 'body': {'detail': 'Invalid email or password'}};
      }
      if (options.method == 'GET' && options.path == '/users/me') {
        return {'status': 404, 'body': {'detail': 'User not found'}};
      }
      if (options.method == 'POST' && options.path == '/users/') {
        return {
          'status': 403,
          'body': {'detail': 'Verified Firebase email is required for registration.'},
        };
      }
      return {'status': 500, 'body': {}};
    });
    final fakeRepo = _FakeAuthRepository(
      onLoginWithEmail: () => right(
        _FakeUserCredential(
          _FakeFirebaseUser(
            uid: 'fb_unverified_1',
            email: 'unverified@example.com',
            idToken: 'unverified-fb-token',
          ),
        ),
      ),
    );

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
        .login('unverified@example.com', 'SomePass!123');

    expect(role, isNull);
    final authState = container.read(authControllerProvider);
    expect(authState.hasError, isTrue);
    expect(authState.error.toString().toLowerCase(), contains('verify your firebase email'));
    expect(fakeRepo.signOutCalls, equals(1));
  });

  test('AuthController.signInWithGoogle surfaces sync failure and signs out so retry stays safe', () async {
    final adapter = _MockAdapter((options) {
      if (options.method == 'GET' && options.path == '/users/me') {
        return {'status': 500, 'body': {'detail': 'Backend temporary error'}};
      }
      return {'status': 500, 'body': {}};
    });
    final fakeRepo = _FakeAuthRepository(
      onSignInWithGoogle: () => right(
        _FakeUserCredential(
          _FakeFirebaseUser(
            uid: 'google_uid_err',
            email: 'gplayer@example.com',
            idToken: 'google-fb-token',
          ),
        ),
      ),
    );

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(adapter)),
        authRepositoryProvider.overrideWithValue(fakeRepo),
      ],
    );
    addTearDown(container.dispose);
    container.listen(authControllerProvider, (_, __) {});

    await container.read(authControllerProvider.notifier).signInWithGoogle();

    final authState = container.read(authControllerProvider);
    expect(authState.hasError, isTrue);
    expect(authState.error.toString(), contains('Backend temporary error'));
    expect(fakeRepo.signOutCalls, equals(1));
  });

  testWidgets('LoginScreen._loginWithGoogle does not navigate to /home when profile is null', (tester) async {
    final fakeRepo = _FakeAuthRepository(
      onSignInWithGoogle: () => right(
        _FakeUserCredential(
          _FakeFirebaseUser(
            uid: 'google_null_profile',
            email: 'nullprofile@example.com',
            idToken: 'google-fb-token',
          ),
        ),
      ),
    );
    // Allow signInWithGoogle sync check to pass, then force fetchUserProfileProvider to resolve null
    final adapter = _MockAdapter((options) {
      if (options.method == 'GET' && options.path == '/users/me') {
        return {
          'status': 200,
          'body': {
            'id': 77,
            'firebase_uid': 'google_null_profile',
            'email': 'nullprofile@example.com',
            'full_name': 'Null Profile Test',
            'role': 'user',
          },
        };
      }
      return {'status': 200, 'body': {}};
    });

    final router = GoRouter(
      initialLocation: '/login',
      routes: [
        GoRoute(path: '/login', builder: (_, __) => const LoginScreen()),
        GoRoute(path: '/home', builder: (_, __) => const Scaffold(body: Text('HOME_SCREEN'))),
      ],
    );

    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          dioClientProvider.overrideWithValue(_buildDio(adapter)),
          authRepositoryProvider.overrideWithValue(fakeRepo),
          fetchUserProfileProvider.overrideWith((ref) async => null),
        ],
        child: MaterialApp.router(routerConfig: router),
      ),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.text('Google'));
    await tester.pumpAndSettle();

    expect(find.text('HOME_SCREEN'), findsNothing);
    expect(find.text('Unable to verify account profile. Please try again.'), findsOneWidget);
  });

  testWidgets('LoginScreen email login does not navigate to /home when Tier 2 sync returns 403', (tester) async {
    final adapter = _MockAdapter((options) {
      if (options.path == '/auth/login') {
        return {'status': 401, 'body': {'detail': 'Invalid email or password'}};
      }
      if (options.method == 'GET' && options.path == '/users/me') {
        return {'status': 404, 'body': {'detail': 'User not found'}};
      }
      if (options.method == 'POST' && options.path == '/users/') {
        return {
          'status': 403,
          'body': {'detail': 'Verified Firebase email is required for registration.'},
        };
      }
      return {'status': 500, 'body': {}};
    });
    final fakeRepo = _FakeAuthRepository(
      onLoginWithEmail: () => right(
        _FakeUserCredential(
          _FakeFirebaseUser(
            uid: 'fb_unverified_widget',
            email: 'unverified@example.com',
            idToken: 'unverified-fb-token',
          ),
        ),
      ),
    );

    final router = GoRouter(
      initialLocation: '/login',
      routes: [
        GoRoute(path: '/login', builder: (_, __) => const LoginScreen()),
        GoRoute(path: '/home', builder: (_, __) => const Scaffold(body: Text('HOME_SCREEN'))),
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

    await tester.tap(find.text('Email & Password'));
    await tester.pumpAndSettle();

    await tester.enterText(find.widgetWithText(TextField, 'user@example.com'), 'unverified@example.com');
    await tester.enterText(find.widgetWithText(TextField, 'Enter password'), 'StrongPass!123');
    await tester.tap(find.text('Login with Email'));
    await tester.pumpAndSettle();

    expect(find.text('HOME_SCREEN'), findsNothing);
    expect(find.textContaining('verify your Firebase email'), findsOneWidget);
  });
}
