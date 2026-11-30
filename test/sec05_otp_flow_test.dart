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
import 'package:turf_app/features/auth/domain/repositories/auth_repository.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_controller.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_providers.dart';
import 'package:turf_app/features/auth/presentation/screens/login_screen.dart';
import 'package:turf_app/features/auth/presentation/screens/otp_verification_screen.dart';

class _FakeFirebaseUser extends Fake implements firebase_auth.User {
  _FakeFirebaseUser({
    required this.uidValue,
    this.phoneValue,
    this.idTokenValue = 'fake-firebase-id-token',
  });

  final String uidValue;
  final String? phoneValue;
  final String idTokenValue;

  @override
  String get uid => uidValue;

  @override
  String? get email => null;

  @override
  String? get phoneNumber => phoneValue;

  @override
  String? get displayName => 'Phone Customer';

  @override
  bool get emailVerified => false;

  @override
  Future<String> getIdToken([bool forceRefresh = false]) async => idTokenValue;
}

class _FakeUserCredential extends Fake implements firebase_auth.UserCredential {
  _FakeUserCredential(this._user);

  final firebase_auth.User? _user;

  @override
  firebase_auth.User? get user => _user;
}

class _FakePhoneAuthCredential extends Fake implements firebase_auth.PhoneAuthCredential {}

class _FakeAuthRepository extends Fake implements AuthRepository {
  _FakeAuthRepository({
    this.currentUserOverride,
    this.onSendPhoneOtp,
    this.onSendPhoneOtpFull,
    this.verifyPhoneOtpResult,
    this.onSignInWithPhoneCredential,
  });

  firebase_auth.User? currentUserOverride;
  void Function({
    required String phoneNumber,
    required Function(String verificationId, int? resendToken) onCodeSent,
    required Function(firebase_auth.FirebaseAuthException error) onVerificationFailed,
  })? onSendPhoneOtp;

  Future<void> Function({
    required String phoneNumber,
    required Function(firebase_auth.PhoneAuthCredential credential) onVerificationCompleted,
    required Function(firebase_auth.FirebaseAuthException error) onVerificationFailed,
    required Function(String verificationId, int? resendToken) onCodeSent,
    required Function(String verificationId) onCodeAutoRetrievalTimeout,
  })? onSendPhoneOtpFull;

  Either<Failure, firebase_auth.UserCredential>? verifyPhoneOtpResult;
  Future<Either<Failure, firebase_auth.UserCredential>> Function(
    firebase_auth.PhoneAuthCredential credential,
  )? onSignInWithPhoneCredential;

  int verifyPhoneOtpCalls = 0;
  int signInWithPhoneCredentialCalls = 0;
  int signOutCalls = 0;

  @override
  Stream<firebase_auth.User?> get authStateChanges => Stream.value(currentUserOverride);

  @override
  Future<void> sendPhoneOtp({
    required String phoneNumber,
    required Function(firebase_auth.PhoneAuthCredential credential) onVerificationCompleted,
    required Function(firebase_auth.FirebaseAuthException error) onVerificationFailed,
    required Function(String verificationId, int? resendToken) onCodeSent,
    required Function(String verificationId) onCodeAutoRetrievalTimeout,
    int? resendToken,
  }) async {
    if (onSendPhoneOtpFull != null) {
      await onSendPhoneOtpFull!(
        phoneNumber: phoneNumber,
        onVerificationCompleted: onVerificationCompleted,
        onVerificationFailed: onVerificationFailed,
        onCodeSent: onCodeSent,
        onCodeAutoRetrievalTimeout: onCodeAutoRetrievalTimeout,
      );
      return;
    }
    onSendPhoneOtp?.call(
      phoneNumber: phoneNumber,
      onCodeSent: onCodeSent,
      onVerificationFailed: onVerificationFailed,
    );
  }

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> verifyPhoneOtp({
    required String verificationId,
    required String smsCode,
  }) async {
    verifyPhoneOtpCalls++;
    return verifyPhoneOtpResult ??
        Left(AuthFailure('Unconfigured Firebase verifyPhoneOtp mock'));
  }

  @override
  Future<Either<Failure, firebase_auth.UserCredential>> signInWithPhoneCredential(
    firebase_auth.PhoneAuthCredential credential,
  ) async {
    signInWithPhoneCredentialCalls++;
    if (onSignInWithPhoneCredential != null) {
      return onSignInWithPhoneCredential!(credential);
    }
    return Left(AuthFailure('Unconfigured Firebase signInWithPhoneCredential mock'));
  }

  @override
  Future<Either<Failure, void>> signOut() async {
    signOutCalls++;
    currentUserOverride = null;
    return const Right(null);
  }
}

class _RecordedRequest {
  _RecordedRequest({
    required this.method,
    required this.path,
    required this.headers,
    this.data,
  });

  final String method;
  final String path;
  final Map<String, dynamic> headers;
  final dynamic data;
}

class _MockAdapter implements HttpClientAdapter {
  _MockAdapter(this.handler);

  final Map<String, dynamic> Function(RequestOptions options) handler;
  final List<_RecordedRequest> recordedRequests = [];

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    recordedRequests.add(
      _RecordedRequest(
        method: options.method,
        path: options.path,
        headers: Map<String, dynamic>.from(options.headers),
        data: options.data,
      ),
    );
    final res = handler(options);
    final status = res['statusCode'] as int? ?? 200;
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
  final dio = Dio(BaseOptions(baseUrl: 'http://localhost:8000/api/v1'));
  dio.httpClientAdapter = adapter;
  return dio;
}

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
  });

  test('sendOtp returns production success without fabricating 123456', () async {
    final adapter = _MockAdapter((options) {
      if (options.path == '/auth/send-otp') {
        return {
          'statusCode': 200,
          'body': {
            'success': true,
            'message': 'OTP sent via SMS gateway',
          },
        };
      }
      return {'statusCode': 404, 'body': {'detail': 'Not found'}};
    });

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(adapter)),
        authRepositoryProvider.overrideWithValue(_FakeAuthRepository()),
      ],
    );
    addTearDown(container.dispose);
    container.listen(authControllerProvider, (_, __) {});

    final res = await container.read(authControllerProvider.notifier).sendOtp('+919876543210');

    expect(res['success'], isTrue);
    expect(res.containsKey('otp'), isFalse);
    expect(res['otp'], isNull);
  });

  test('sendOtp returns failure and detail message on HTTP 503', () async {
    final adapter = _MockAdapter((options) {
      return {
        'statusCode': 503,
        'body': {'detail': 'SMS provider not configured on server'},
      };
    });

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(adapter)),
        authRepositoryProvider.overrideWithValue(_FakeAuthRepository()),
      ],
    );
    addTearDown(container.dispose);
    container.listen(authControllerProvider, (_, __) {});

    final res = await container.read(authControllerProvider.notifier).sendOtp('+919876543210');

    expect(res['success'], isFalse);
    expect(res['otp'], isNull);
    expect(res['error'], contains('SMS provider not configured'));
  });

  test('sendOtpUnified falls back cleanly to backend without 123456 and fails if backend fails', () async {
    final fakeRepo = _FakeAuthRepository(
      onSendPhoneOtp: ({required phoneNumber, required onCodeSent, required onVerificationFailed}) {
        onVerificationFailed(
          firebase_auth.FirebaseAuthException(
            code: 'app-not-authorized',
            message: 'Firebase app not authorized',
          ),
        );
      },
    );

    final okAdapter = _MockAdapter((options) {
      if (options.path == '/auth/send-otp') {
        return {
          'statusCode': 200,
          'body': {'success': true, 'message': 'OTP dispatched'},
        };
      }
      return {'statusCode': 404, 'body': {'detail': 'Not found'}};
    });

    final okContainer = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(okAdapter)),
        authRepositoryProvider.overrideWithValue(fakeRepo),
      ],
    );
    addTearDown(okContainer.dispose);
    okContainer.listen(authControllerProvider, (_, __) {});

    final okRes = await okContainer.read(authControllerProvider.notifier).sendOtpUnified('+919876543210');
    expect(okRes['success'], isTrue);
    expect(okRes['method'], 'backend_fallback');
    expect(okRes['otp'], isNull);

    final failAdapter = _MockAdapter((options) {
      return {'statusCode': 503, 'body': {'detail': 'No SMS provider'}};
    });

    final failContainer = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(failAdapter)),
        authRepositoryProvider.overrideWithValue(fakeRepo),
      ],
    );
    addTearDown(failContainer.dispose);
    failContainer.listen(authControllerProvider, (_, __) {});

    final failRes = await failContainer.read(authControllerProvider.notifier).sendOtpUnified('+919876543210');
    expect(failRes['success'], isFalse);
    expect(failRes['method'], 'backend_fallback');
    expect(failRes['otp'], isNull);
    expect(failRes['error'], isNotEmpty);
  });

  test('verifyOtp with isFirebase=true uses Firebase verification + profile sync with ID token and NEVER calls /auth/verify-otp', () async {
    final fbUser = _FakeFirebaseUser(
      uidValue: 'fb-phone-uid-1',
      phoneValue: '+919876543210',
      idTokenValue: 'firebase-phone-id-token',
    );
    final fakeRepo = _FakeAuthRepository(
      currentUserOverride: fbUser,
      verifyPhoneOtpResult: Right(_FakeUserCredential(fbUser)),
    );

    final adapter = _MockAdapter((options) {
      if (options.method == 'GET' && options.path == '/users/me') {
        return {'statusCode': 404, 'body': {'detail': 'User not found'}};
      }
      if (options.method == 'POST' && options.path == '/users/') {
        return {
          'statusCode': 200,
          'body': {
            'id': 42,
            'firebase_uid': 'fb-phone-uid-1',
            'full_name': 'Phone Customer',
            'phone': '+919876543210',
            'role': 'user',
          },
        };
      }
      return {'statusCode': 500, 'body': {'detail': 'Unexpected path'}};
    });

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(adapter)),
        authRepositoryProvider.overrideWithValue(fakeRepo),
      ],
    );
    addTearDown(container.dispose);
    container.listen(authControllerProvider, (_, __) {});

    final ok = await container.read(authControllerProvider.notifier).verifyOtp(
          '+919876543210',
          '654321',
          verificationId: 'fb-verification-id',
          isFirebase: true,
        );

    expect(ok, isTrue);
    expect(fakeRepo.verifyPhoneOtpCalls, 1);
    expect(adapter.recordedRequests.any((r) => r.path == '/auth/verify-otp'), isFalse);

    final syncReq = adapter.recordedRequests.singleWhere((r) => r.path == '/users/');
    expect(syncReq.headers['Authorization'], 'Bearer firebase-phone-id-token');
  });

  test('verifyOtp with isFirebase=true rejects Firebase error and never falls back to backend /auth/verify-otp', () async {
    final fakeRepo = _FakeAuthRepository(
      verifyPhoneOtpResult: Left(AuthFailure('Invalid SMS verification code')),
    );
    final adapter = _MockAdapter((_) => {'statusCode': 200, 'body': {}});

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(adapter)),
        authRepositoryProvider.overrideWithValue(fakeRepo),
      ],
    );
    addTearDown(container.dispose);
    container.listen(authControllerProvider, (_, __) {});

    final ok = await container.read(authControllerProvider.notifier).verifyOtp(
          '+919876543210',
          '999999',
          verificationId: 'fb-verification-id',
          isFirebase: true,
        );

    expect(ok, isFalse);
    expect(container.read(authControllerProvider).hasError, isTrue);
    expect(adapter.recordedRequests.any((r) => r.path == '/auth/verify-otp'), isFalse);
  });

  test('verifyOtp with isFirebase=false rejects invalid backend OTP cleanly', () async {
    final adapter = _MockAdapter((options) {
      if (options.path == '/auth/verify-otp') {
        return {
          'statusCode': 400,
          'body': {'detail': 'Invalid or expired OTP code'},
        };
      }
      return {'statusCode': 404, 'body': {}};
    });

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(adapter)),
        authRepositoryProvider.overrideWithValue(_FakeAuthRepository()),
      ],
    );
    addTearDown(container.dispose);
    container.listen(authControllerProvider, (_, __) {});

    final ok = await container.read(authControllerProvider.notifier).verifyOtp(
          '+919876543210',
          '123456',
          isFirebase: false,
        );

    expect(ok, isFalse);
    expect(container.read(authControllerProvider).hasError, isTrue);
    expect(adapter.recordedRequests.any((r) => r.path == '/auth/verify-otp'), isTrue);
  });

  testWidgets('OtpVerificationScreen hides fake SMS preview and 123456 when initialOtp is null', (tester) async {
    final adapter = _MockAdapter((_) => {'statusCode': 200, 'body': {}});
    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          dioClientProvider.overrideWithValue(_buildDio(adapter)),
          authRepositoryProvider.overrideWithValue(_FakeAuthRepository()),
        ],
        child: const MaterialApp(
          home: OtpVerificationScreen(
            phoneNumber: '+919876543210',
            initialOtp: null,
            verificationId: 'fb-verification-id',
            isFirebase: true,
          ),
        ),
      ),
    );
    await tester.pump();

    expect(find.textContaining('123456'), findsNothing);
    expect(find.textContaining('SMS Received'), findsNothing);
    expect(find.text('Auto-Fill'), findsNothing);
  });

  testWidgets('LoginScreen blocks navigation to /otp-verification when sendOtpUnified fails', (tester) async {
    final fakeRepo = _FakeAuthRepository(
      onSendPhoneOtp: ({required phoneNumber, required onCodeSent, required onVerificationFailed}) {
        onVerificationFailed(
          firebase_auth.FirebaseAuthException(
            code: 'too-many-requests',
            message: 'Quota exceeded',
          ),
        );
      },
    );
    final adapter = _MockAdapter((options) {
      return {
        'statusCode': 503,
        'body': {'detail': 'SMS gateway unavailable right now'},
      };
    });

    final router = GoRouter(
      initialLocation: '/login',
      routes: [
        GoRoute(path: '/login', builder: (_, __) => const LoginScreen()),
        GoRoute(path: '/otp-verification', builder: (_, __) => const Scaffold(body: Text('OTP_SCREEN'))),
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

    await tester.enterText(find.byType(TextField).first, '9876543210');
    await tester.tap(find.text('Continue with Phone'));
    await tester.pumpAndSettle();

    expect(find.text('OTP_SCREEN'), findsNothing);
    expect(find.text('HOME_SCREEN'), findsNothing);
    expect(find.textContaining('SMS gateway unavailable'), findsOneWidget);
  });

  test('sendOtpUnified completes instant verification, syncs Firebase profile, and cancels fallback timeout', () async {
    final fbUser = _FakeFirebaseUser(
      uidValue: 'fb-instant-uid',
      phoneValue: '+919876543210',
      idTokenValue: 'instant-firebase-id-token',
    );
    final fakeRepo = _FakeAuthRepository(
      onSendPhoneOtpFull: ({
        required phoneNumber,
        required onVerificationCompleted,
        required onVerificationFailed,
        required onCodeSent,
        required onCodeAutoRetrievalTimeout,
      }) async {
        onVerificationCompleted(_FakePhoneAuthCredential());
      },
      onSignInWithPhoneCredential: (_) async {
        // Exceed firebaseTimeout to prove timer cancellation prevents backend fallback race
        await Future<void>.delayed(const Duration(milliseconds: 40));
        return Right(_FakeUserCredential(fbUser));
      },
    );

    final adapter = _MockAdapter((options) {
      if (options.method == 'GET' && options.path == '/users/me') {
        return {'statusCode': 404, 'body': {'detail': 'Not found'}};
      }
      if (options.method == 'POST' && options.path == '/users/') {
        return {
          'statusCode': 200,
          'body': {
            'id': 91,
            'firebase_uid': 'fb-instant-uid',
            'full_name': 'Instant User',
            'phone': '+919876543210',
            'role': 'user',
          },
        };
      }
      return {'statusCode': 500, 'body': {'detail': 'Unexpected path'}};
    });

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(adapter)),
        authRepositoryProvider.overrideWithValue(fakeRepo),
      ],
    );
    addTearDown(container.dispose);
    container.listen(authControllerProvider, (_, __) {});

    final res = await container.read(authControllerProvider.notifier).sendOtpUnified(
          '+919876543210',
          firebaseTimeout: const Duration(milliseconds: 10),
        );

    expect(res['success'], isTrue);
    expect(res['autoVerified'], isTrue);
    expect(res['method'], 'firebase_auto_verified');
    expect(fakeRepo.signInWithPhoneCredentialCalls, 1);
    expect(adapter.recordedRequests.any((r) => r.path == '/auth/send-otp'), isFalse);
    final syncReq = adapter.recordedRequests.singleWhere((r) => r.path == '/users/');
    expect(syncReq.headers['Authorization'], 'Bearer instant-firebase-id-token');
  });

  testWidgets('sendOtpUnified handles instant verification credential failure cleanly without authenticating or navigating', (tester) async {
    final fakeRepo = _FakeAuthRepository(
      onSendPhoneOtpFull: ({
        required phoneNumber,
        required onVerificationCompleted,
        required onVerificationFailed,
        required onCodeSent,
        required onCodeAutoRetrievalTimeout,
      }) async {
        onVerificationCompleted(_FakePhoneAuthCredential());
      },
      onSignInWithPhoneCredential: (_) async {
        return Left(AuthFailure('Instant verification credential expired'));
      },
    );
    final adapter = _MockAdapter((_) => {'statusCode': 500, 'body': {'detail': 'Unexpected'}});

    final router = GoRouter(
      initialLocation: '/login',
      routes: [
        GoRoute(path: '/login', builder: (_, __) => const LoginScreen()),
        GoRoute(path: '/otp-verification', builder: (_, __) => const Scaffold(body: Text('OTP_SCREEN'))),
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

    await tester.enterText(find.byType(TextField).first, '9876543210');
    await tester.tap(find.text('Continue with Phone'));
    await tester.pumpAndSettle();

    expect(find.text('OTP_SCREEN'), findsNothing);
    expect(find.text('HOME_SCREEN'), findsNothing);
    expect(find.textContaining('Instant verification credential expired'), findsOneWidget);
    expect(adapter.recordedRequests.any((r) => r.path == '/auth/send-otp'), isFalse);
  });

  test('sendOtpUnified signs out and surfaces error when instant verification profile sync fails', () async {
    final fbUser = _FakeFirebaseUser(
      uidValue: 'fb-instant-sync-fail',
      phoneValue: '+919876543210',
      idTokenValue: 'instant-fail-token',
    );
    final fakeRepo = _FakeAuthRepository(
      onSendPhoneOtpFull: ({
        required phoneNumber,
        required onVerificationCompleted,
        required onVerificationFailed,
        required onCodeSent,
        required onCodeAutoRetrievalTimeout,
      }) async {
        onVerificationCompleted(_FakePhoneAuthCredential());
      },
      onSignInWithPhoneCredential: (_) async => Right(_FakeUserCredential(fbUser)),
    );

    final adapter = _MockAdapter((options) {
      return {'statusCode': 500, 'body': {'detail': 'Backend sync failed'}};
    });

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(adapter)),
        authRepositoryProvider.overrideWithValue(fakeRepo),
      ],
    );
    addTearDown(container.dispose);
    container.listen(authControllerProvider, (_, __) {});

    final res = await container.read(authControllerProvider.notifier).sendOtpUnified('+919876543210');

    expect(res['success'], isFalse);
    expect(res['autoVerified'], isFalse);
    expect(fakeRepo.signOutCalls, 1);
    expect(container.read(authControllerProvider).hasError, isTrue);
    expect(adapter.recordedRequests.any((r) => r.path == '/auth/send-otp'), isFalse);
  });

  test('sendOtpUnified falls back cleanly to backend OTP when Firebase times out without resolving', () async {
    final fakeRepo = _FakeAuthRepository(
      onSendPhoneOtpFull: ({
        required phoneNumber,
        required onVerificationCompleted,
        required onVerificationFailed,
        required onCodeSent,
        required onCodeAutoRetrievalTimeout,
      }) async {
        // Deliberately do not fire any callback to test timeout handling.
      },
    );

    final adapter = _MockAdapter((options) {
      if (options.path == '/auth/send-otp') {
        return {
          'statusCode': 200,
          'body': {'success': true, 'message': 'Fallback SMS dispatched'},
        };
      }
      return {'statusCode': 404, 'body': {}};
    });

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(_buildDio(adapter)),
        authRepositoryProvider.overrideWithValue(fakeRepo),
      ],
    );
    addTearDown(container.dispose);
    container.listen(authControllerProvider, (_, __) {});

    final res = await container.read(authControllerProvider.notifier).sendOtpUnified(
          '+919876543210',
          firebaseTimeout: const Duration(milliseconds: 25),
        );

    expect(res['success'], isTrue);
    expect(res['method'], 'backend_fallback');
    expect(res['autoVerified'], isNull);
    expect(adapter.recordedRequests.any((r) => r.path == '/auth/send-otp'), isTrue);
  });
}
