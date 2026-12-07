import 'dart:async';
import 'package:dio/dio.dart';
import 'package:firebase_auth/firebase_auth.dart' as fb;
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:fpdart/fpdart.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:turf_app/core/error/failure.dart';
import 'package:turf_app/core/providers/api_client.dart';
import 'package:turf_app/core/services/realtime_service.dart';
import 'package:turf_app/core/services/session_manager.dart';
import 'package:turf_app/features/auth/domain/repositories/auth_repository.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_controller.dart';
import 'package:turf_app/features/auth/presentation/controllers/auth_providers.dart';
import 'package:turf_app/features/home/data/match_repository.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

class _FakeLogoutAuthRepo implements AuthRepository {
  bool signOutCalled = false;

  @override
  Stream<fb.User?> get authStateChanges => const Stream.empty();

  @override
  Future<Either<Failure, void>> signOut() async {
    signOutCalled = true;
    return const Right(null);
  }

  @override
  Future<Either<Failure, fb.UserCredential>> loginWithEmail(String email, String password) =>
      throw UnimplementedError();

  @override
  Future<Either<Failure, fb.UserCredential>> loginWithPhone(String phoneNumber, String password) =>
      throw UnimplementedError();

  @override
  Future<Either<Failure, fb.UserCredential>> signUpWithEmail(
          String email, String password, String username, String contact) =>
      throw UnimplementedError();

  @override
  Future<Either<Failure, fb.UserCredential>> signInWithGoogle() => throw UnimplementedError();

  @override
  Future<void> sendPhoneOtp({
    required String phoneNumber,
    required Function(String verificationId, int? resendToken) onCodeSent,
    required Function(fb.FirebaseAuthException error) onVerificationFailed,
    required Function(fb.PhoneAuthCredential credential) onVerificationCompleted,
    required Function(String verificationId) onCodeAutoRetrievalTimeout,
    int? resendToken,
  }) async {}

  @override
  Future<Either<Failure, fb.UserCredential>> verifyPhoneOtp(
          {required String verificationId, required String smsCode}) =>
      throw UnimplementedError();

  @override
  Future<Either<Failure, fb.UserCredential>> signInWithPhoneCredential(fb.PhoneAuthCredential credential) =>
      throw UnimplementedError();
}

class _FakeWebSocketSink implements WebSocketSink {
  final StreamController<dynamic> controller = StreamController<dynamic>.broadcast();
  final void Function(int? closeCode) onClosed;

  _FakeWebSocketSink(this.onClosed);

  @override
  void add(dynamic data) => controller.add(data);

  @override
  void addError(Object error, [StackTrace? stackTrace]) => controller.addError(error, stackTrace);

  @override
  Future addStream(Stream stream) => controller.addStream(stream);

  @override
  Future close([int? closeCode, String? closeReason]) async {
    onClosed(closeCode);
    if (!controller.isClosed) {
      await controller.close();
    }
  }

  @override
  Future get done => controller.done;
}

class _FakeWebSocketChannel implements WebSocketChannel {
  final StreamController<dynamic> _incoming = StreamController<dynamic>.broadcast();
  int? _closeCode;

  @override
  int? get closeCode => _closeCode;

  @override
  String? get closeReason => null;

  @override
  String? get protocol => null;

  @override
  Future<void> get ready => Future.value();

  @override
  Stream get stream => _incoming.stream;

  @override
  late final WebSocketSink sink = _FakeWebSocketSink((code) => _closeCode = code);

  void simulateServerClose(int code) {
    _closeCode = code;
    if (!_incoming.isClosed) {
      _incoming.close();
    }
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  FlutterSecureStorage.setMockInitialValues({});

  test('RealtimeService attaches Authorization header and omits token from WS URI', () async {
    Uri? capturedUri;
    Map<String, dynamic>? capturedHeaders;
    int connectCount = 0;

    final service = RealtimeService(
      tokenProvider: ({bool forceRefresh = false}) async => 'jwt_secret_abc.123',
      channelFactory: (uri, {headers, protocols}) {
        connectCount += 1;
        capturedUri = uri;
        capturedHeaders = headers;
        return _FakeWebSocketChannel();
      },
    );
    addTearDown(service.dispose);

    service.connectToChannel('user/42');
    await Future<void>.delayed(const Duration(milliseconds: 30));

    expect(connectCount, equals(1));
    expect(capturedUri?.path, endsWith('/user/42'));
    expect(capturedUri?.queryParameters.containsKey('token'), isFalse);
    expect(capturedUri.toString().contains('jwt_secret_abc'), isFalse);
    expect(capturedHeaders?['Authorization'], equals('Bearer jwt_secret_abc.123'));
  });

  test('RealtimeService skips WS connection when unauthenticated', () async {
    int connectCount = 0;
    final service = RealtimeService(
      tokenProvider: ({bool forceRefresh = false}) async => null,
      channelFactory: (uri, {headers, protocols}) {
        connectCount += 1;
        return _FakeWebSocketChannel();
      },
    );
    addTearDown(service.dispose);

    service.connectToChannel('booking_updates');
    await Future<void>.delayed(const Duration(milliseconds: 30));

    expect(connectCount, equals(0));
    expect(service.isConnected('booking_updates'), isFalse);
  });

  test('RealtimeService stops tight-loop reconnects when closed with 1008 and no fresh token exists', () async {
    int connectCount = 0;
    late _FakeWebSocketChannel activeChannel;

    final service = RealtimeService(
      tokenProvider: ({bool forceRefresh = false}) async => 'revoked_jwt_token',
      channelFactory: (uri, {headers, protocols}) {
        connectCount += 1;
        activeChannel = _FakeWebSocketChannel();
        return activeChannel;
      },
    );
    addTearDown(service.dispose);

    service.connectToChannel('user/7');
    await Future<void>.delayed(const Duration(milliseconds: 30));
    expect(connectCount, equals(1));

    activeChannel.simulateServerClose(1008);
    await Future<void>.delayed(const Duration(milliseconds: 60));

    expect(connectCount, equals(1));
    expect(service.isConnected('user/7'), isFalse);
  });

  test('AuthController.logout revokes backend token, clears SessionManager, and tears down sockets', () async {
    SharedPreferences.setMockInitialValues({
      'auth_token': 'customer_active_jwt',
      'saved_auth_email': 'player@example.com',
    });
    SessionManager.setToken('customer_active_jwt');

    bool logoutEndpointHit = false;
    final fakeDio = Dio(BaseOptions(baseUrl: 'http://test'));
    fakeDio.interceptors.add(
      InterceptorsWrapper(
        onRequest: (options, handler) {
          if (options.path == '/auth/logout') {
            logoutEndpointHit = true;
          }
          handler.resolve(Response(requestOptions: options, statusCode: 200, data: {'success': true}));
        },
      ),
    );

    final fakeAuthRepo = _FakeLogoutAuthRepo();
    final realtimeService = RealtimeService(
      tokenProvider: ({bool forceRefresh = false}) async => 'customer_active_jwt',
      channelFactory: (uri, {headers, protocols}) => _FakeWebSocketChannel(),
    );

    final container = ProviderContainer(
      overrides: [
        dioClientProvider.overrideWithValue(fakeDio),
        authRepositoryProvider.overrideWithValue(fakeAuthRepo),
        realtimeServiceProvider.overrideWithValue(realtimeService),
      ],
    );
    addTearDown(container.dispose);

    realtimeService.connectToChannel('community');
    MatchRepository.instance.attachTestScoreboardChannel(_FakeWebSocketChannel());
    await Future<void>.delayed(const Duration(milliseconds: 30));
    expect(realtimeService.isConnected('community'), isTrue);
    expect(MatchRepository.instance.hasActiveScoreboardSocket, isTrue);

    await container.read(authControllerProvider.notifier).logout();

    expect(logoutEndpointHit, isTrue);
    expect(fakeAuthRepo.signOutCalled, isTrue);
    expect(realtimeService.isConnected('community'), isFalse);
    expect(MatchRepository.instance.hasActiveScoreboardSocket, isFalse);
    expect(SessionManager.token, isNull);
  });
}
